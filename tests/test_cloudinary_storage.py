import os
import unittest
from unittest.mock import patch

import cloudinary
from cloudinary import uploader

from cloudinary_storage import CloudinaryStorageError, configured_cloud_name, is_cloudinary_delivery_url, upload_image


class CloudinaryStorageTests(unittest.TestCase):
    def test_url_allowlist_is_limited_to_configured_cloud(self):
        with patch.dict(os.environ, {"CLOUDINARY_URL": "cloudinary://key:secret@school-cloud"}):
            self.assertEqual(configured_cloud_name(), "school-cloud")
            self.assertTrue(is_cloudinary_delivery_url("https://res.cloudinary.com/school-cloud/image/upload/v1/fyyapik/gallery/photo.png"))
            self.assertFalse(is_cloudinary_delivery_url("https://res.cloudinary.com/other-cloud/image/upload/photo.png"))
            self.assertFalse(is_cloudinary_delivery_url("http://res.cloudinary.com/school-cloud/image/upload/photo.png"))
            self.assertFalse(is_cloudinary_delivery_url("https://example.invalid/school-cloud/image/upload/photo.png"))
            self.assertFalse(is_cloudinary_delivery_url("https://res.cloudinary.com/school-cloud/image/upload/photo.png?next=https://example.invalid"))

    def test_upload_uses_secure_cloudinary_sdk_and_returns_only_delivery_url(self):
        content = b"\\x89PNG\\r\\n\\x1a\\nfixture"
        secure_url = "https://res.cloudinary.com/school-cloud/image/upload/v1/fyyapik/gallery/" + "a" * 32 + ".png"
        with patch.dict(os.environ, {"CLOUDINARY_URL": "cloudinary://api-key:top-secret@school-cloud"}), \
                patch.object(cloudinary, "config") as config_mock, \
                patch.object(uploader, "upload", return_value={"secure_url": secure_url}) as upload_mock:
            result = upload_image(content, "png", public_id="a" * 32)
        self.assertEqual(result, secure_url)
        config_mock.assert_called_once_with(cloud_name="school-cloud", api_key="api-key", api_secret="top-secret", secure=True)
        args, kwargs = upload_mock.call_args
        self.assertEqual(args[0].read(), content)
        self.assertEqual(args[0].name, "" + "a" * 32 + ".png")
        self.assertEqual(kwargs["folder"], "fyyapik/gallery")
        self.assertEqual(kwargs["resource_type"], "image")
        self.assertFalse(kwargs["overwrite"])
        self.assertEqual(kwargs["allowed_formats"], ["png"])
        self.assertEqual(kwargs["timeout"], 20)

    def test_missing_credentials_fail_closed(self):
        with patch.dict(os.environ, {"CLOUDINARY_URL": ""}):
            with self.assertRaises(CloudinaryStorageError):
                upload_image(b"data", "png", public_id="b" * 32)

    def test_provider_error_does_not_leak_sdk_details(self):
        with patch.dict(os.environ, {"CLOUDINARY_URL": "cloudinary://api-key:top-secret@school-cloud"}), \
                patch.object(cloudinary, "config"), \
                patch.object(uploader, "upload", side_effect=RuntimeError("top-secret provider response")):
            with self.assertRaises(CloudinaryStorageError) as caught:
                upload_image(b"data", "png", public_id="c" * 32)
        self.assertNotIn("top-secret", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
