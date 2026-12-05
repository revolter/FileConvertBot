# -*- coding: utf-8 -*-

import datetime

LOGS_FORMAT = '%(asctime)s - %(name)s - %(levelname)s - %(message)s'

GENERIC_DATE_FORMAT = '%Y-%m-%d'
GENERIC_DATE_TIME_FORMAT = f'{GENERIC_DATE_FORMAT} %H:%M:%S'

EPOCH_DATE = datetime.datetime(1970, 1, 1)

MAX_VIDEO_NOTE_LENGTH = 60
MAX_VIDEO_NOTE_SIZE = 638
MAX_VIDEO_NOTE_FILE_SIZE = 12 * 1024 * 1024

PDF_POINTS_PER_INCH = 72
PDF_RENDER_DPI = 200
MAX_PDF_PAGE_SIZE = 2560

MAX_PHOTO_SIDES_RATIO = 20
MAX_PHOTO_SIDES_SUM = 10000

AUDIO_CODEC_NAMES = ['aac', 'mp3']

VIDEO_CODEC_NAMES = ['h264', 'hevc', 'mpeg4', 'vp6', 'vp8']
VIDEO_NOTE_CROP_OFFSET_PARAMS = 'abs(in_w - in_h) / 2'
VIDEO_NOTE_CROP_SIZE_PARAMS = 'min(in_w, in_h)'
VIDEO_NOTE_SCALE_SIZE_PARAMS = 'min(min(in_w, in_h), {})'.format(MAX_VIDEO_NOTE_SIZE)


class OutputType:
    NONE = 'none'
    AUDIO = 'audio'
    VIDEO = 'video'
    VIDEO_NOTE = 'video_note'
    PHOTO = 'photo'
    STICKER = 'sticker'
    FILE = 'file'
