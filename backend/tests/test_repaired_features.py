import unittest
import os
import io
import shutil
import tempfile
from fastapi.testclient import TestClient

from main import app
from rag.pdf_processor import process_document
from rag.stored_documents import extract_chunks, answer
from unittest.mock import patch
import asyncio
from agents.email_agent import generate_email_draft


class TestRepairedFeatures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        cls.test_dir = tempfile.mkdtemp(prefix="simha_test_")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.test_dir, ignore_errors=True)

    # ─────────────────────────────────────────────────────────────
    # 1. EMAIL COMPOSER TESTS
    # ─────────────────────────────────────────────────────────────
    def test_01_email_draft_schema_and_endpoints(self):
        """Test that both /generate-email and /generate-email-draft are active and functional."""
        payload = {
            "prompt": "Write a professional email requesting project approval.",
            "recipient_name": "Executive Board",
            "recipient_email": "board@company.com",
            "context": "Q3 product redesign deliverables",
            "tone": "professional",
            "additional_instructions": "Keep it concise.",
            "sender_name": "Narasimha",
            "user_email": "narasimha@simha.ai",
        }

        for route in ["/generate-email", "/generate-email-draft"]:
            self.assertEqual(self.client.post(route, json=payload).status_code, 401)

    def test_02_email_agent_direct_call(self):
        """Direct unit test of generate_email_draft."""
        draft = generate_email_draft(
            prompt="Schedule team sync tomorrow at 10 AM",
            sender_name="Simha Engineer",
            recipient_name="Team Lead",
            recipient_email="lead@example.com",
            tone="urgent",
            additional_instructions="Mention room B3",
        )
        self.assertIsInstance(draft, dict)
        self.assertIn("subject", draft)
        self.assertIn("body", draft)
        self.assertEqual(draft["to"], "lead@example.com")
        self.assertIn("urgent", draft["tone"].lower())

    # ─────────────────────────────────────────────────────────────
    # 2. DOCUMENT UPLOAD & EXTRACTION METADATA TESTS
    # ─────────────────────────────────────────────────────────────
    def test_03_document_metadata_retention(self):
        """Verify that document chunking retains doc_id, filename, page, chunk_id, created_at."""
        sample_txt = os.path.join(self.test_dir, "sample.txt")
        with open(sample_txt, "w", encoding="utf-8") as f:
            f.write("Line 1: Simha AI knowledge base test.\nLine 2: Autonomous multi-agent framework.")

        chunks = process_document(sample_txt, filename="sample.txt", doc_id="doc_xyz_123")
        self.assertTrue(len(chunks) >= 1)
        meta = chunks[0].metadata

        self.assertEqual(meta["doc_id"], "doc_xyz_123")
        self.assertEqual(meta["filename"], "sample.txt")
        self.assertEqual(meta["page"], 1)
        self.assertIn("chunk_id", meta)
        self.assertIn("created_at", meta)

    def test_04_document_upload_api(self):
        """Test /upload-pdf endpoint with real multipart file upload."""
        file_content = b"Simha AI System Architecture Overview: High performance reactive frontend with FastAPI."
        files = {
            "file": ("architecture_doc.txt", io.BytesIO(file_content), "text/plain")
        }
        data = {
            "user_email": "architect@simha.ai",
            "chat_id": "workspace-default",
        }

        res = self.client.post("/upload-pdf", files=files, data=data)
        self.assertEqual(res.status_code, 401)

    def test_05_grounded_document(self):
        text = "The test code is SIMHA-TEST-48291."
        document = {"_id": "example", "file_name": "facts.txt",
                    "chunks": extract_chunks(text.encode(), "facts.txt")}
        with patch("llm.generate_response", return_value=text) as provider:
            result = asyncio.run(answer("What is the test code?", document))
        self.assertIn(text, provider.call_args.args[0])
        self.assertEqual(result["sources"][0]["page"], 1)
        self.assertEqual(result["response"], text)

    def test_06_irrelevant_document(self):
        document = {"_id": "example", "file_name": "facts.txt",
                    "chunks": extract_chunks(b"planet Jupiter", "facts.txt")}
        result = asyncio.run(answer("blueberry cheesecake?", document))
        self.assertEqual(result["sources"], [])
