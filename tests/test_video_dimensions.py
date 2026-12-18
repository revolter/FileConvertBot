import io
import subprocess
import unittest
from unittest.mock import AsyncMock, patch

import telegram

import telegram_utils
import utils


class VideoDimensionsTest(unittest.IsolatedAsyncioTestCase):
    async def test_upload_includes_the_converted_dimensions(self):
        bot = AsyncMock()
        video = io.BytesIO(b'converted video')

        with patch('subprocess.run') as probe:
            probe.return_value.stdout = b'360x640\n'
            await telegram_utils.send_video(bot, 1, 2, video, 'caption', telegram.Chat.PRIVATE)

        self.assertEqual(probe.call_args.kwargs['input'], video.getvalue())
        self.assertEqual(video.tell(), 0)
        bot.send_video.assert_awaited_once()
        args = bot.send_video.await_args
        self.assertIs(args.args[1], video)
        self.assertEqual((args.kwargs['width'], args.kwargs['height']), (360, 640))
        self.assertEqual(args.kwargs['caption'], 'caption')
        self.assertTrue(args.kwargs['supports_streaming'])
        self.assertIsNotNone(args.kwargs['reply_markup'])

    async def test_probe_failure_does_not_prevent_upload(self):
        bot = AsyncMock()

        with patch('subprocess.run', side_effect=subprocess.CalledProcessError(1, 'ffprobe')):
            await telegram_utils.send_video(bot, 1, 2, io.BytesIO(b'video'), None, telegram.Chat.GROUP)

        bot.send_video.assert_awaited_once()
        kwargs = bot.send_video.await_args.kwargs
        self.assertIsNone(kwargs['width'])
        self.assertIsNone(kwargs['height'])
        self.assertIsNone(kwargs['reply_markup'])

    def test_missing_or_invalid_dimensions_are_not_sent(self):
        for output in (b'', b'0x0', b'640x', b'N/A'):
            with self.subTest(output=output), patch('subprocess.run') as probe:
                probe.return_value.stdout = output
                self.assertEqual(utils.get_video_dimensions(b'video'), (None, None))
