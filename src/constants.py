# -*- coding: utf-8 -*-

import datetime
import re

LOGS_FORMAT = '%(asctime)s - %(name)s - %(levelname)s - %(message)s'

GENERIC_DATE_FORMAT = '%Y-%m-%d'
GENERIC_DATE_TIME_FORMAT = f'{GENERIC_DATE_FORMAT} %H:%M:%S'

EPOCH_DATE = datetime.datetime(1970, 1, 1)

MAX_ROUNDED_VIDEO_LENGTH = 60
MAX_ROUNDED_VIDEO_SIZE = 638
MAX_ROUNDED_VIDEO_FILE_SIZE = 12 * 1024 * 1024

PDF_POINTS_PER_INCH = 72
PDF_RENDER_DPI = 200
MAX_PDF_PAGE_SIZE = 2560

MAX_PHOTO_SIDES_RATIO = 20
MAX_PHOTO_SIDES_SUM = 10000

# Telegram shows a flat line for voice messages that are bigger than about 1 MB.
# Some room is left, because the file can end up a bit bigger than computed.
MAX_VOICE_MESSAGE_SIZE = 950 * 1000
MIN_VOICE_MESSAGE_BITRATE = 32 * 1000
MAX_VOICE_MESSAGE_BITRATE = 96 * 1000

AUDIO_CODEC_NAMES = ['aac', 'mp3']

VIDEO_CODEC_NAMES = ['h264', 'hevc', 'mpeg4', 'vp6', 'vp8']

# Some videos are stored with pixels that aren't square, which Telegram
# sometimes ignores, showing them stretched.
SQUARE_PIXELS_FILTER = "scale='if(eq(sar, 1), iw, trunc(iw * sar / 2) * 2)':ih, setsar=1"

# The links that are converted in groups. All the other ones are ignored there.
SHORT_VIDEO_LINK_PATTERN = re.compile(
    r'(https?://)?([\w-]+\.)*('
    r'tiktok\.com/@[\w.-]*/video/|'
    r'tiktok\.com/t/|'
    r'(vm|vt)\.tiktok\.com/|'
    r'instagram\.com/([\w.]+/)?reels?/|'
    r'facebook\.com/(reel|share/r)/|'
    r'youtube\.com/shorts/'
    r')[\w-]',
    re.IGNORECASE
)

ROUNDED_VIDEO_CROP_OFFSET_PARAMS = 'abs(in_w - in_h) / 2'
ROUNDED_VIDEO_CROP_SIZE_PARAMS = 'min(in_w, in_h)'
ROUNDED_VIDEO_SCALE_SIZE_PARAMS = 'min(min(in_w, in_h), {})'.format(MAX_ROUNDED_VIDEO_SIZE)


class OutputType:
    NONE = 'none'
    AUDIO = 'audio'
    VIDEO = 'video'
    ROUNDED_VIDEO = 'rounded_video'
    PHOTO = 'photo'
    STICKER = 'sticker'
    FILE = 'file'
