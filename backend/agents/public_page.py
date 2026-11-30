"""Fetch a bounded public web page, pinning DNS results on each redirect."""
import asyncio
import ipaddress
import socket

import httpx


async def fetch_public_page(raw_url):
    url = httpx.URL(raw_url)
    async with asyncio.timeout(20), httpx.AsyncClient(trust_env=False, timeout=8) as client:
        for _ in range(4):
            if url.scheme not in {"http", "https"} or not url.host or url.userinfo or url.port not in {None, 80, 443}:
                raise ValueError("Use a public HTTP or HTTPS URL.")
            port = url.port or (443 if url.scheme == "https" else 80)
            records = await asyncio.get_running_loop().getaddrinfo(url.host, port, type=socket.SOCK_STREAM)
            addresses = [ipaddress.ip_address(record[4][0]) for record in records]
            if not addresses or any(not ip.is_global or ip.is_multicast or getattr(ip, "ipv4_mapped", None)
                                    or getattr(ip, "sixtofour", None) or getattr(ip, "teredo", None)
                                    for ip in addresses):
                raise ValueError("The URL must resolve to a public web server.")
            pinned = url.copy_with(host=str(addresses[0]))
            headers = {"Host": url.netloc.decode("ascii"), "Accept-Encoding": "identity"}
            async with client.stream("GET", pinned, headers=headers,
                                     extensions={"sni_hostname": url.raw_host.decode("ascii")}) as response:
                if response.is_redirect:
                    url = url.join(response.headers["location"])
                    continue
                response.raise_for_status()
                media = response.headers.get("content-type", "").split(";")[0].lower()
                if media not in {"text/html", "text/plain", "application/xhtml+xml"}:
                    raise ValueError("The URL must contain a text or HTML page.")
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ValueError("Unsupported response encoding.")
                data = bytearray()
                async for block in response.aiter_raw():
                    if len(data) + len(block) > 1_000_000:
                        raise ValueError("Page exceeds the download limit.")
                    data.extend(block)
                return data.decode("utf-8", errors="replace")
    raise ValueError("Too many redirects.")
