import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.social.exceptions import SocialError
from apps.social.models import SocialAccount, SocialPost
from apps.social.reel_publishing import publish_reel
from apps.social.reel_upload import read_reel
from apps.social.services import require_post_content
from apps.users.models import CustomUser


@override_settings(SOCIAL_OPENAI_API_KEY="", SOCIAL_GEMINI_API_KEY="")
class ReelUploadTests(TestCase):
    def setUp(self):
        self.client.force_login(
            CustomUser.objects.create_user(username="upload-admin", is_superuser=True)
        )
        self.url = reverse("social:reel_new") + "?upload=1"
        self.data = {
            "action": "upload",
            "facebook_caption": "FB",
            "instagram_caption": "IG",
            "post_to_facebook": "on",
            "post_to_instagram": "on",
        }

    def test_upload_editor_and_validation(self):
        page = self.client.get(self.url)
        self.assertContains(page, 'enctype="multipart/form-data"')
        self.assertNotContains(page, 'name="reel_prompt"')
        self.assertContains(
            self.client.get(reverse("social:reel_new")), 'name="reel_prompt"'
        )
        for filename in ("bad.mp4", "bad.png"):
            self.client.post(
                self.url,
                {**self.data, "video": SimpleUploadedFile(filename, b"not video")},
            )
        self.client.post(self.url, self.data)
        self.assertFalse(SocialPost.objects.filter(is_reel=True).exists())
        with (
            self.assertRaises(SocialError),
            patch("apps.social.reel_upload.MAX_VIDEO_BYTES", 1),
        ):
            read_reel(SimpleUploadedFile("big.mp4", b"12"))

    @skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "Requires FFmpeg")
    def test_upload_preview_and_edit(self):
        with TemporaryDirectory() as folder:
            for extension in ("mp4", "mov"):
                path = Path(folder, "clip." + extension)
                subprocess.run(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-f",
                        "lavfi",
                        "-i",
                        "color=blue:s=90x160:r=30",
                        "-f",
                        "lavfi",
                        "-i",
                        "anullsrc",
                        "-t",
                        "3",
                        "-c:v",
                        "libx264",
                        "-c:a",
                        "aac",
                        str(path),
                    ],
                    check=True,
                )
                response = self.client.post(
                    self.url,
                    {
                        **self.data,
                        "video": SimpleUploadedFile(path.name, path.read_bytes()),
                    },
                )
                self.assertEqual(response.status_code, 302)
                post = SocialPost.objects.latest("pk")
                require_post_content(post)
                self.assertEqual(post.reel_job["source"], "upload")
                self.assertEqual(post.selected_networks(), ["facebook", "instagram"])
                self.assertEqual(post.status, "draft")
                self.assertContains(self.client.get(response.url), "Review & schedule")
                video = bytes(post.video_data)
                preview = self.client.get(
                    reverse("social:video", args=[post.pk]), HTTP_RANGE="bytes=0-11"
                )
                self.assertEqual(preview.content, video[:12])
                edit = {
                    **self.data,
                    "revision": post.updated_at.isoformat(),
                    "instagram_caption": "Updated",
                }
                del edit["post_to_facebook"]
                self.assertEqual(self.client.post(response.url, edit).status_code, 302)
                self.client.post(response.url, {**edit, "instagram_caption": "Stale"})
                post.refresh_from_db()
                self.assertEqual(post.instagram_caption, "Updated")
                self.assertEqual(post.selected_networks(), ["instagram"])
                self.assertEqual(bytes(post.video_data), video)
                require_post_content(post)

    @override_settings(
        SOCIAL_PUBLIC_BASE_URL="https://example.org", SOCIAL_META_GRAPH_VERSION="v21.0"
    )
    def test_upload_uses_both_reel_publishers(self):
        with patch(
            "apps.social.reel_views.read_reel", return_value=b"normalized video"
        ):
            self.client.post(
                self.url,
                {**self.data, "video": SimpleUploadedFile("clip.mp4", b"clip")},
            )
        post = SocialPost.objects.latest("pk")
        with (
            patch("apps.social.reel_publishing.decrypt_text", return_value="fake"),
            patch(
                "apps.social.reel_publishing._graph",
                side_effect=[
                    {"video_id": "123"},
                    {"success": True},
                    {"success": True},
                    {"status": {"publishing_phase": {"status": "complete"}}},
                    {"id": "222"},
                    {"status_code": "FINISHED"},
                    {"id": "333"},
                    {},
                ],
            ) as graph,
        ):
            for network, expected in [("facebook", "123"), ("instagram", "333")]:
                account = SocialAccount(network=network, external_id="456")
                self.assertEqual(publish_reel(post, account)["external_id"], expected)
            self.assertEqual(
                graph.call_args_list[2].kwargs["data"]["description"], "FB"
            )
            self.assertEqual(graph.call_args_list[4].kwargs["data"]["caption"], "IG")
            self.assertEqual(
                graph.call_args_list[4].kwargs["data"]["media_type"], "REELS"
            )
