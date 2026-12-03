import { useCallback, useEffect, useRef, useState } from "react";
import API from "../services/api";
import "./ProBilling.css";

let checkoutLoad;
function loadCheckout() {
  if (window.Razorpay) return Promise.resolve();
  if (!checkoutLoad) {
    checkoutLoad = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "https://checkout.razorpay.com/v1/checkout.js";
      script.onload = resolve;
      script.onerror = () => {
        script.remove();
        checkoutLoad = undefined;
        reject(new Error("Checkout unavailable"));
      };
      document.head.appendChild(script);
    });
  }
  return checkoutLoad;
}

const money = paise => new Intl.NumberFormat("en-IN", {
  style: "currency", currency: "INR", maximumFractionDigits: 2,
}).format(paise / 100);

export default function ProBilling({ user, onLegal, onPaymentSuccess }) {
  return <BillingAccount key={user?.uid || user?.email || "anonymous"} user={user} onLegal={onLegal} onPaymentSuccess={onPaymentSuccess} />;
}

function BillingAccount({ user, onLegal, onPaymentSuccess }) {
  const [bill, setBill] = useState(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const running = useRef(false);
  const refresh = useCallback(signal => API.get("/api/payments/billing", { signal })
    .then(({ data }) => {
      if (!signal?.aborted) {
        setBill(data);
        setFailed(false);
      }
    })
    .catch(() => {
      if (!signal?.aborted) setFailed(true);
    }), []);
  useEffect(() => {
    const controller = new AbortController();
    if (user?.email) refresh(controller.signal);
    return () => controller.abort();
  }, [refresh, user?.email]);

  async function buy(plan) {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    setMessage("");
    function release() {
      running.current = false;
      setBusy(false);
    }
    try {
      await loadCheckout();
      const { data } = await API.post("/api/payments/create-order", { plan }, { skipRetry: true });
      const checkout = new window.Razorpay({
        key: data.key_id, order_id: data.order_id, amount: data.amount,
        currency: data.currency, name: "Simha AI", description: bill.plans[plan].name,
        prefill: { email: user.email, name: user.displayName || "" },
        modal: { ondismiss: release },
        handler: async result => {
          try {
            const verify = await API.post("/api/payments/verify", result);
            setMessage(verify.data.status === "captured" ? "Payment confirmed." : "Payment processing. Refresh billing to check its status.");
            if (verify.data.status === "captured") onPaymentSuccess?.();
          } catch {
            setMessage("Confirmation is pending. Check billing before paying again.");
          } finally {
            await refresh();
            release();
          }
        },
      });
      checkout.on("payment.failed", async (resp) => {
        setMessage(resp?.error?.description || "Payment was not completed.");
        await refresh();
        release();
      });
      checkout.open();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setMessage(typeof detail === "string" ? detail : "Checkout is unavailable. Please try again.");
      release();
    }
  }

  return <section className="pro-billing" aria-labelledby="pro-title">
    <h2 id="pro-title">Simha Pro</h2>
    {!user?.email ? <p>Sign in to view your plan and billing history.</p> :
      failed ? <p role="alert">Billing is unavailable. <button onClick={() => refresh()}>Retry</button></p> :
      !bill ? <p role="status">Loading billing.</p> : <>
        <p>Current plan <strong>{bill.plan === "pro" ? "Pro" : "Free"}</strong>
          {bill.expires && <> · Expires {new Date(bill.expires).toLocaleDateString("en-IN")}</>}</p>
        {bill.checkout_mode === "disabled" && <p role="status">Checkout is not available yet.</p>}
        {bill.checkout_mode === "test" && <p role="status">Razorpay Test Mode. No real charge.</p>}
        <div className="pro-options">{Object.entries(bill.plans).map(([key, plan]) =>
          <div key={key}><h3>{plan.name}</h3><p>{money(plan.amount)} for {plan.days} days</p>
            <button disabled={busy || bill.plan === "pro" || !["test", "live"].includes(bill.checkout_mode)} onClick={() => buy(key)}>Choose {plan.name}</button></div>)}</div>
        <nav aria-label="Checkout policies">{[["terms","Terms"],["privacy","Privacy"],["refund","Refunds and cancellations"]].map(([key,label]) =>
          <button key={key} onClick={() => onLegal(key)}>{label}</button>)}</nav>
        <h3>Payment history</h3>
        {bill.payments.length ? <ul>{bill.payments.map(p =>
          <li key={p._id}>{money(p.amount)} · {p.status} · Receipt {p.receipt}</li>)}</ul> : <p>No payments yet.</p>}
        <button onClick={() => refresh()}>Refresh billing</button>
      </>}
    <p role="status">{message}</p>
  </section>;
}

