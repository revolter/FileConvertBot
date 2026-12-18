# -*- coding: utf-8 -*-

import logging
import subprocess
import typing

import pdf2image
import ffmpeg

import constants

logger = logging.getLogger(__name__)


def get_file_size(video_data: typing.Dict[str, typing.Any]) -> typing.Optional[int]:
    if video_data.get('protocol') in ['m3u8', 'm3u8_native']:
        return None

    info = ffmpeg.probe(video_data['url'], show_entries='format=size')
    size = info.get('format', {}).get('size')

    if size is None:
        return None

    return int(size)


def get_video_dimensions(video: bytes) -> typing.Tuple[typing.Optional[int], typing.Optional[int]]:
    # Probe the converted MP4, since FFmpeg may have rotated the source during conversion.
    try:
        result = subprocess.run(
            [
                'ffprobe', '-v', 'error', '-select_streams', 'v:0',
                '-show_entries', 'stream=width,height', '-of', 'csv=s=x:p=0', 'pipe:0'
            ],
            input=video,
            capture_output=True,
            check=True,
            timeout=10
        )
        width, height = map(int, result.stdout.strip().split(b'x'))

        if width > 0 and height > 0:
            return width, height
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        logger.warning(f'Could not determine video dimensions: {error}')

    return None, None


def has_audio_stream(video_url: typing.Optional[str]) -> bool:
    if not video_url:
        return False

    info = ffmpeg.probe(video_url, select_streams='a', show_entries='format=:streams=index')
    streams = info.get('streams', [])

    return len(streams) > 0


def convert(output_type: str, input_video_url: typing.Optional[str] = None, input_audio_url: typing.Optional[str] = None) -> typing.Optional[bytes]:
    try:
        if output_type == constants.OutputType.AUDIO:
            return (
                ffmpeg
                    .input(input_audio_url)
                    .output('pipe:', format='opus', strict='-2')
                    .global_args('-nostdin')
                    .run(capture_stdout=True)
            )[0]
        elif output_type == constants.OutputType.VIDEO:
            if input_audio_url is None:
                return (
                    ffmpeg
                        .input(input_video_url)
                        .output('pipe:', format='mp4', movflags='frag_keyframe+empty_moov', strict='-2')
                        .global_args('-nostdin')
                        .run(capture_stdout=True)
                )[0]
            else:
                input_video = ffmpeg.input(input_video_url)
                input_audio = ffmpeg.input(input_audio_url)

                return (
                    ffmpeg
                        .output(input_video, input_audio, 'pipe:', format='mp4', movflags='frag_keyframe+empty_moov', strict='-2')
                        .global_args('-nostdin')
                        .run(capture_stdout=True)
                )[0]
        elif output_type == constants.OutputType.VIDEO_NOTE:
            # Copied from https://github.com/kkroening/ffmpeg-python/issues/184#issuecomment-504390452.

            ffmpeg_input = (
                ffmpeg
                    .input(input_video_url, t=constants.MAX_VIDEO_NOTE_LENGTH)
            )
            ffmpeg_input_video = (
                ffmpeg_input
                    .video
                    .crop(
                        constants.VIDEO_NOTE_CROP_OFFSET_PARAMS,
                        constants.VIDEO_NOTE_CROP_OFFSET_PARAMS,
                        constants.VIDEO_NOTE_CROP_SIZE_PARAMS,
                        constants.VIDEO_NOTE_CROP_SIZE_PARAMS
                    )
                    .filter(
                        'scale',
                        constants.VIDEO_NOTE_SCALE_SIZE_PARAMS,
                        constants.VIDEO_NOTE_SCALE_SIZE_PARAMS
                    )
            )

            ffmpeg_output: ffmpeg.nodes.OutputStream

            if has_audio_stream(input_video_url):
                ffmpeg_input_audio = ffmpeg_input.audio
                ffmpeg_joined = ffmpeg.concat(ffmpeg_input_video, ffmpeg_input_audio, v=1, a=1).node
                ffmpeg_output = ffmpeg.output(ffmpeg_joined[0], ffmpeg_joined[1], 'pipe:', format='mp4', movflags='frag_keyframe+empty_moov', strict='-2')
            else:
                ffmpeg_joined = ffmpeg.concat(ffmpeg_input_video, v=1).node
                ffmpeg_output = ffmpeg.output(ffmpeg_joined[0], 'pipe:', format='mp4', movflags='frag_keyframe+empty_moov', strict='-2')

            return ffmpeg_output.run(capture_stdout=True, cmd=['ffmpeg', '-nostdin'])[0]
        elif output_type == constants.OutputType.FILE:
            return (
                ffmpeg
                    .input(input_audio_url)
                    .output('pipe:', format='mp3', strict='-2')
                    .global_args('-nostdin')
                    .run(capture_stdout=True)
            )[0]
    except ffmpeg.Error as error:
        logger.error(f'ffmpeg error: {error}')

    return None


def get_pdf_page_render_size(pdf_bytes: bytes) -> typing.Optional[int]:
    info = pdf2image.pdfinfo_from_bytes(pdf_bytes)
    width, _, height = info['Page size'].split()[:3]

    longest_side = max(float(width), float(height)) / constants.PDF_POINTS_PER_INCH * constants.PDF_RENDER_DPI

    if longest_side > constants.MAX_PDF_PAGE_SIZE:
        return constants.MAX_PDF_PAGE_SIZE

    return None


def fits_photo_limits(width: int, height: int) -> bool:
    if width + height > constants.MAX_PHOTO_SIDES_SUM:
        return False

    return max(width, height) / min(width, height) <= constants.MAX_PHOTO_SIDES_RATIO


def get_size_string_from_bytes(bytes_count: int, suffix='B') -> str:
    """
    Partially copied from https://stackoverflow.com/a/1094933/865175.
    """

    converted_bytes_count = float(bytes_count)

    for unit in ['', 'K', 'M', 'G', 'T', 'P', 'E', 'Z']:
        if abs(converted_bytes_count) < 1000.0:
            return '%3.1f %s%s' % (converted_bytes_count, unit, suffix)

        converted_bytes_count /= 1000.0

    return '%.1f %s%s' % (converted_bytes_count, 'Y', suffix)
