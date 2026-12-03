"""Owner-scoped résumé revocation, encrypted storage and provider minimization."""
import asyncio
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException, UploadFile
from starlette.datastructures import Headers

from services import draft_generator, resume
from test_agent_mode import FakeCollection


def _upload(data=b"Owner: Ada Example develops Python data pipelines"):
    return UploadFile(BytesIO(data), filename="sample.txt", headers=Headers({"content-type": "text/plain"}))


def test_upload_never_stores_readable_text_and_old_rows_remain_readable(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "private-test-key")
    col = FakeCollection()
    monkeypatch.setattr(resume, "_get_db", lambda: SimpleNamespace(agent_resumes=col))
    col.docs.append({"_id": "legacy", "userId": "other", "extractedText": "Legacy plain text"})

    async def run():
        raw = b"Owner: Ada Example develops Python data pipelines"
        result = await resume.upload_resume(_upload(raw), "owner")
        saved = next(x for x in col.docs if x["userId"] == "owner")
        assert "extractedText" not in saved
        assert raw not in saved["encryptedExtractedText"]
        assert raw not in saved["encryptedAttachment"]
        assert (await resume.get_resume_attachment("owner", result["attachmentVersion"]))[0] == raw
        assert await resume.get_resume_meta("owner") == result
        assert await resume.get_resume_text("owner") == raw.decode()
        assert await resume.get_resume_text("other") == "Legacy plain text"
        with pytest.raises(HTTPException) as error:
            await resume.get_resume_attachment("other", result["attachmentVersion"])
        assert error.value.status_code == 409

    asyncio.run(run())


def test_no_upload_without_encryption(monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    db = Mock(side_effect=AssertionError("Do not contact storage when encryption is unavailable"))
    monkeypatch.setattr(resume, "_get_db", db)
    with pytest.raises(HTTPException) as error:
        asyncio.run(resume.upload_resume(_upload(), "owner"))
    assert error.value.status_code == 503
    db.assert_not_called()


def test_deletion_revokes_file_before_cleanup_retry_without_losing_inflight_status(monkeypatch):
    col = FakeCollection()
    col.docs.append({"_id": "resume0", "userId": "owner", "attachmentVersion": "version0",
                     "encryptedAttachment": b"sealed", "encryptedExtractedText": b"sealed", "format": "txt"})
    batches, queue, drafts = (AsyncMock() for _ in range(3))
    db = SimpleNamespace(agent_resumes=col, agent_outreach_batches=batches, agent_send_queue=queue, agent_drafts=drafts)
    monkeypatch.setattr(resume, "_get_db", lambda: db)

    async def run():
        async def verify_reference_revoked(*args, **kwargs):
            assert await resume.get_resume_meta("owner") is None
            with pytest.raises(HTTPException) as gone:
                await resume.get_resume_attachment("owner", "version0")
            assert gone.value.status_code == 409
            raise RuntimeError("cleanup interrupted")

        batches.update_many.side_effect = verify_reference_revoked
        with pytest.raises(RuntimeError):
            await resume.delete_resume("owner")
        assert col.docs[0]["deletePending"] is True
        batches.update_many.side_effect = None
        batches.update_many.reset_mock()
        assert await resume.delete_resume("owner") is True
        assert not col.docs

    asyncio.run(run())
    assert batches.update_many.await_count == 2
    cancel, redact = [call.args for call in batches.update_many.await_args_list]
    assert cancel[0] == {"userId": "owner", "resumeVersion": "version0", "status": {"$in": ["previewed", "approved", "paused"]}}
    assert cancel[1]["$set"]["status"] == "cancelled"
    assert "status" not in redact[1]["$set"]
    assert redact[1]["$set"]["resumeRevoked"] is True
    assert "items.$[].body" in redact[1]["$set"]
    assert queue.update_many.await_count == 2
    queue_filter = queue.update_many.await_args_list[0].args[0]
    assert "sending" not in queue_filter["status"]["$in"]
    assert queue_filter["$or"] == [
        {"metadata.resumeVersion": "version0"}, {"metadata.privacyResumeVersion": "version0"},
    ]
    assert "status" not in queue.update_many.await_args_list[1].args[1]["$set"]
    assert all(call.args[0]["userId"] == "owner" for call in drafts.update_many.await_args_list)


def test_provider_omits_contact_details_but_keeps_qualification_context(monkeypatch):
    provider = Mock(return_value="SUBJECT: Engineering application\nBODY:\nHello, I work with Python.")
    monkeypatch.setattr(draft_generator, "generate_response", provider)
    result = draft_generator.generate_outreach_draft(
        company_name="Labs", company_url="https://jobs.example.test", role="Software Engineering", goal="job",
        resume_text="Name: Ada Example\n42 Main Street\nada@example.test | +91 (987) 654-3210\n"
                    "https://www.linkedin.com/in/ada-example\nDeveloped a Python pipeline in 2022 - 2026.",
        recipient_email="hiring.private@example.test",
        instructions="Please mention Python. My other email is other@example.test.",
    )
    assert result["subject"] == "Engineering application"
    prompt = provider.call_args.kwargs["prompt"]
    assert all(value not in prompt for value in (
        "ada@example.test", "42 Main Street", "987", "ada-example", "other@example.test",
        "hiring.private@example.test", "Ada Example",
    ))
    assert "Developed a Python pipeline in 2022 - 2026." in prompt


class _RetiringCollection(FakeCollection):
    async def update_one(self, filt, update, upsert=False):
        from test_agent_mode import _matches

        target = next((row for row in self.docs if _matches(row, filt)), None)
        result = await super().update_one(filt, update, upsert)
        if target is not None:
            for key in update.get("$unset", {}):
                target.pop(key, None)
            for key, value in update.get("$addToSet", {}).items():
                values = target.setdefault(key, [])
                if value not in values:
                    values.append(value)
            for key, value in update.get("$pull", {}).items():
                if key in target:
                    target[key] = [item for item in target[key] if item != value]
        return result


def test_replacement_revokes_old_version_and_retries_interrupted_retirement(monkeypatch):
    from pymongo.errors import OperationFailure

    monkeypatch.setenv("SECRET_KEY", "private-test-key")
    col = _RetiringCollection()
    db = SimpleNamespace(agent_resumes=col)
    monkeypatch.setattr(resume, "_get_db", lambda: db)
    redact = AsyncMock(side_effect=OperationFailure("temporary database failure"))
    monkeypatch.setattr(resume, "_redact_outreach", redact)

    async def run():
        old = await resume.upload_resume(_upload(), "owner")
        old_version = old["attachmentVersion"]
        replacement = b"Updated resume scoped to the new attachment version"
        new = await resume.upload_resume(_upload(replacement), "owner")
        new_version = new["attachmentVersion"]
        assert new_version != old_version
        assert col.docs[0]["retiredVersions"] == [old_version]
        assert await resume.get_resume_text("owner", expected_version=old_version) is None
        assert await resume.get_resume_text("owner", expected_version=new_version) == replacement.decode()
        assert (await resume.get_resume_attachment("owner", new_version))[0] == replacement
        with pytest.raises(HTTPException) as stale:
            await resume.get_resume_attachment("owner", old_version)
        assert stale.value.status_code == 409
        assert [call.args[2] for call in redact.await_args_list] == [old_version]
        redact.reset_mock(side_effect=True)
        assert await resume.delete_resume("owner")
        assert set(call.args[2] for call in redact.await_args_list) == {new_version, old_version}
        assert not col.docs

    asyncio.run(run())
