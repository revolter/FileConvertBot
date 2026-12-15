import io
import unittest

from PIL import Image

import utils


class StickerOrientationTest(unittest.TestCase):
    def test_camera_rotation_is_applied_to_sticker_pixels(self):
        with Image.new('RGB', (48, 24), 'red') as image, io.BytesIO() as source:
            image.paste('blue', (24, 0, 48, 24))
            exif = Image.Exif()
            exif[274] = 6  # Rotate 90 degrees clockwise.
            image.save(source, format='JPEG', exif=exif)

            result = utils.convert_to_sticker(source)

        with Image.open(io.BytesIO(result)) as sticker:
            self.assertEqual(sticker.format, 'WEBP')
            self.assertEqual(sticker.size, (24, 48))
            self.assertNotIn(274, sticker.getexif())
            # WebP is lossy, so compare the dominant channels.
            top = sticker.getpixel((12, 6))
            bottom = sticker.getpixel((12, 42))
            self.assertGreater(top[0], top[2])
            self.assertGreater(bottom[2], bottom[0])

    def test_untagged_transparent_image_keeps_its_orientation_and_alpha(self):
        with Image.new('RGBA', (48, 24), (255, 0, 0, 128)) as image, io.BytesIO() as source:
            image.save(source, format='PNG')
            result = utils.convert_to_sticker(source)

        with Image.open(io.BytesIO(result)) as sticker:
            self.assertEqual(sticker.size, (48, 24))
            self.assertEqual(sticker.getpixel((12, 6))[3], 128)
