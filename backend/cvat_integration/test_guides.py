"""Guideline theo Project đồng bộ annotation guide của CVAT (guides.py, guide_views.py) — CVAT giả trong bộ nhớ."""

from unittest import mock

from accounts.testing import ProjectFixture
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from projects.models import Dataset

from . import guides

UUID_A = "11111111-1111-1111-1111-111111111111"
UUID_B = "22222222-2222-2222-2222-222222222222"


class FakeCvat:
    """Giữ guide / asset như CVAT: cập nhật markdown thì xoá asset không còn được nhắc."""

    def __init__(self, guides_by_project=None):
        self.projects = {pid: {"guide_id": gid} for pid, gid in (guides_by_project or {}).items()}
        self.guides = {
            gid: {"id": gid, "markdown": "", "updated_date": "2026-12-02T10:00:00Z"} for gid in self.projects
        }
        self.assets = {}
        self.next_uuid = iter([UUID_A, UUID_B])

    def get_project(self, pid):
        return self.projects.setdefault(pid, {"guide_id": None})

    def get_guide(self, gid):
        return self.guides[gid]

    def create_project_guide(self, pid, markdown=""):
        gid = 100 + len(self.guides)
        self.guides[gid] = {"id": gid, "markdown": markdown, "updated_date": None}
        self.projects[pid] = {"guide_id": gid}
        return self.guides[gid]

    def update_guide_markdown(self, gid, markdown):
        self.guides[gid]["markdown"] = markdown
        for uuid in [u for u, a in self.assets.items() if a["guide"] == gid and u not in markdown]:
            del self.assets[uuid]

    def upload_guide_asset(self, gid, filename, content, content_type):
        uuid = next(self.next_uuid)
        self.assets[uuid] = {
            "guide": gid,
            "name": filename,
            "content": content,
            "type": content_type,
        }
        return {"uuid": uuid, "filename": filename}

    def download_guide_asset(self, uuid, max_bytes):
        return self.assets[uuid]["content"], self.assets[uuid]["type"]


@override_settings(
    CVAT_URL="http://cvat.test",
    CVAT_PUBLIC_URL="http://cvat.test",
    CVAT_ACCESS_TOKEN="t",
)
class ProjectGuideTests(TestCase):
    def setUp(self):
        self.f = f = ProjectFixture()
        self.oms = f.dataset
        self.oms.cvat_project_id = 7
        self.oms.name = "OMS"
        self.oms.save()
        self.other = Dataset.objects.create(project=f.project, name="DMS", cvat_project_id=8)
        f.job(annotator=f.ann1)  # ann1 có job ở OMS, không có job ở DMS
        self.cvat = FakeCvat()
        patcher = mock.patch.object(guides, "CvatClient", return_value=self.cvat)
        patcher.start()
        self.addCleanup(patcher.stop)

    def url(self, path=""):
        return self.f.url(f"project-guides/{path}")

    def test_parse_guide_splits_files_and_text(self):
        md = f"Quy tắc chung\n\n[Hướng dẫn.pdf](/api/assets/{UUID_A})\n\n![mẫu](/api/assets/{UUID_B})\n"
        files, text = guides.parse_guide(md)
        self.assertEqual(
            [(x["name"], x["kind"]) for x in files],
            [("Hướng dẫn.pdf", "pdf"), ("mẫu", "image")],
        )
        self.assertEqual(text, "Quy tắc chung")

    def test_pm_sees_all_projects_annotator_only_projects_with_own_jobs(self):
        pm = self.f.client(self.f.pm).get(self.url()).data
        self.assertEqual([p["name"] for p in pm["projects"]], ["DMS", "OMS"])
        self.assertTrue(pm["can_upload"])
        ann = self.f.client(self.f.ann1).get(self.url()).data
        self.assertEqual([p["name"] for p in ann["projects"]], ["OMS"])
        self.assertFalse(ann["can_upload"])
        # Không có job ở DMS → không xem được guideline của DMS (404, không lộ project).
        self.assertEqual(
            self.f.client(self.f.ann1).get(self.url(f"{self.other.pk}/")).status_code,
            404,
        )

    def test_pm_upload_creates_guide_links_file_and_viewer_can_download(self):
        pdf = SimpleUploadedFile("Guideline OMS.pdf", b"%PDF-1.4 test", content_type="application/pdf")
        r = self.f.client(self.f.pm).post(self.url(f"{self.oms.pk}/files/"), {"file": pdf}, format="multipart")
        self.assertEqual(r.status_code, 201)
        markdown = next(iter(self.cvat.guides.values()))["markdown"]
        self.assertIn(f"[Guideline OMS.pdf](/api/assets/{UUID_A})", markdown)  # link giữ file không bị CVAT xoá
        detail = self.f.client(self.f.ann1).get(self.url(f"{self.oms.pk}/")).data
        self.assertEqual(
            [(x["name"], x["kind"]) for x in detail["files"]],
            [("Guideline OMS.pdf", "pdf")],
        )
        self.assertEqual(detail["cvat_url"], "http://cvat.test/projects/7/guide")
        file = self.f.client(self.f.ann1).get(self.url(f"{self.oms.pk}/files/{UUID_A}/"))
        self.assertEqual(
            (file.status_code, file.content, file["Content-Type"]),
            (200, b"%PDF-1.4 test", "application/pdf"),
        )

    def test_guide_edited_on_cvat_shows_on_vanohub(self):
        self.cvat.create_project_guide(7, f"Ghi chú từ CVAT\n\n[Quy tắc.pdf](/api/assets/{UUID_B})")
        detail = self.f.client(self.f.pm).get(self.url(f"{self.oms.pk}/")).data
        self.assertEqual(detail["text"], "Ghi chú từ CVAT")
        self.assertEqual([x["uuid"] for x in detail["files"]], [UUID_B])

    def test_delete_removes_link_and_cvat_drops_asset(self):
        pdf = SimpleUploadedFile("a.pdf", b"%PDF", content_type="application/pdf")
        self.f.client(self.f.pm).post(self.url(f"{self.oms.pk}/files/"), {"file": pdf}, format="multipart")
        r = self.f.client(self.f.pm).delete(self.url(f"{self.oms.pk}/files/{UUID_A}/"))
        self.assertEqual(r.status_code, 204)
        self.assertNotIn(UUID_A, self.cvat.assets)

    def test_only_pm_uploads_and_only_pdf_or_images(self):
        doc = SimpleUploadedFile("a.docx", b"x", content_type="application/vnd.openxmlformats")
        pm = self.f.client(self.f.pm).post(self.url(f"{self.oms.pk}/files/"), {"file": doc}, format="multipart")
        self.assertEqual(pm.status_code, 400)
        pdf = SimpleUploadedFile("a.pdf", b"%PDF", content_type="application/pdf")
        ann = self.f.client(self.f.ann1).post(self.url(f"{self.oms.pk}/files/"), {"file": pdf}, format="multipart")
        self.assertEqual(ann.status_code, 403)
