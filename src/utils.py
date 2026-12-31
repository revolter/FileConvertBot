# -*- coding: utf-8 -*-

import functools
import io
import logging
import typing

import av
import pdf2image
import ffmpeg
import telegram.constants
import yt_dlp

import constants

logger = logging.getLogger(__name__)


def should_convert_link_in_group(link: str) -> bool:
    return any(website in link for website in constants.GROUP_LINK_WEBSITES)


def get_link_input_options(yt_dl: yt_dlp.YoutubeDL) -> typing.Dict[str, str]:
    # Some websites, like TikTok, refuse to send the video without the cookies
    # that they set when yt-dlp opened the page.
    cookies = ''.join(
        f'{cookie.name}={cookie.value}; path={cookie.path}; domain={cookie.domain};\r\n'
        for cookie in yt_dl.cookiejar
    )

    return {'cookies': cookies} if cookies else {}


def get_file_size(video_data: typing.Dict[str, typing.Any], **input_options: str) -> typing.Optional[int]:
    if video_data.get('protocol') in ['m3u8', 'm3u8_native']:
        return None

    info = ffmpeg.probe(video_data['url'], show_entries='format=size', **input_options)
    size = info.get('format', {}).get('size')

    if size is None:
        return None

    return int(size)


def has_audio_stream(video_url: typing.Optional[str]) -> bool:
    if not video_url:
        return False

    info = ffmpeg.probe(video_url, select_streams='a', show_entries='format=:streams=index')
    streams = info.get('streams', [])

    return len(streams) > 0


def should_copy_video(video_url: typing.Optional[str], **input_options: str) -> bool:
    info = ffmpeg.probe(
        video_url,
        select_streams='v',
        # FIXME: Use `stream_side_data=rotation` again after the migration to
        # Docker (#95). It needs at least ffprobe 6.0.
        show_entries='format=:streams=codec_name,sample_aspect_ratio:stream_side_data_list',
        **input_options
    )
    streams = info.get('streams', [])

    return all(
        stream.get('codec_name') == 'h264'
        and stream.get('sample_aspect_ratio', '1:1') == '1:1'
        and not any(side_data.get('rotation') for side_data in stream.get('side_data_list', []))
        for stream in streams
    )


def should_copy_audio(media_url: typing.Optional[str], **input_options: str) -> bool:
    info = ffmpeg.probe(media_url, select_streams='a', show_entries='format=:streams=codec_name', **input_options)
    streams = info.get('streams', [])

    return all(stream.get('codec_name') == 'aac' for stream in streams)


def get_duration(media_url: str) -> typing.Optional[int]:
    try:
        info = ffmpeg.probe(media_url, show_entries='format=duration')
    except ffmpeg.Error as error:
        logger.error(f'ffprobe error: {error}')

        return None

    duration = info.get('format', {}).get('duration')

    if duration is None:
        return None

    return round(float(duration))


def get_voice_message_bitrate(duration: typing.Optional[int]) -> typing.Optional[int]:
    if not duration:
        return None

    bitrate = constants.MAX_VOICE_MESSAGE_SIZE * 8 // duration

    if bitrate < constants.MIN_VOICE_MESSAGE_BITRATE:
        return None

    return min(bitrate, constants.MAX_VOICE_MESSAGE_BITRATE)


def should_convert_opus(input_audio_url: str, file_size: int) -> bool:
    if file_size <= telegram.constants.FileSizeLimit.VOICE_NOTE_FILE_SIZE:
        return False

    duration = get_duration(input_audio_url)

    return get_voice_message_bitrate(duration) is not None


def get_video_dimensions(video_url: str) -> typing.Tuple[typing.Optional[int], typing.Optional[int]]:
    try:
        info = ffmpeg.probe(video_url, select_streams='v:0', show_entries='stream=width,height')
    except ffmpeg.Error as error:
        logger.error(f'ffprobe error: {error}')

        return None, None

    streams = info.get('streams', [])

    if len(streams) == 0:
        return None, None

    stream = streams[0]

    return stream['width'], stream['height']


def log_ffmpeg_errors(function: typing.Callable[..., typing.Optional[bytes]]) -> typing.Callable[..., typing.Optional[bytes]]:
    @functools.wraps(function)
    def wrapper(*args: typing.Any, **kwargs: typing.Any) -> typing.Optional[bytes]:
        try:
            return function(*args, **kwargs)
        except (ffmpeg.Error, av.FFmpegError) as error:
            logger.error(f'ffmpeg error: {error}')

        return None

    return wrapper


@log_ffmpeg_errors
def convert_to_opus(input_audio_url: str) -> typing.Optional[bytes]:
    duration = get_duration(input_audio_url)
    bitrate = get_voice_message_bitrate(duration)
    bitrate_options = {'audio_bitrate': bitrate, 'vbr': 'constrained'} if bitrate is not None else {}

    return (
        ffmpeg
            .input(input_audio_url)
            .output('pipe:', format='opus', strict='-2', **bitrate_options)
            .global_args('-nostdin')
            .run(capture_stdout=True)
    )[0]


def defragment_mp4(fragmented_mp4_bytes: bytes) -> bytes:
    """
    Repackage a fragmented MP4 as a normal one, in memory and without
    re-encoding it.

    ffmpeg can only write fragmented MP4s to a pipe, because for normal ones it
    has to go back and fill in the start of the file. Safari shows a wrong,
    shorter length for the fragmented ones.
    """

    with io.BytesIO() as output_bytes:
        with (
            av.open(io.BytesIO(fragmented_mp4_bytes), mode='r') as input_container,
            av.open(
                output_bytes,
                mode='w',
                format='mp4',
                # Moves the index to the start of the file, so that the video
                # can be played while it's downloading.
                options={'movflags': 'faststart'},
                # Used for reading back what was already written, while moving
                # it to make room for the index.
                io_open=lambda *_: io.BytesIO(output_bytes.getvalue())
            ) as output_container
        ):
            output_streams = {
                input_stream.index: output_container.add_stream_from_template(input_stream) for input_stream in input_container.streams
            }

            for packet in input_container.demux():
                # The demuxer ends each stream with an empty packet.
                if packet.dts is None:
                    continue

                packet.stream = output_streams[packet.stream_index]

                output_container.mux(packet)

        return output_bytes.getvalue()


@log_ffmpeg_errors
def convert_to_mp4(input_video_url: typing.Optional[str], input_audio_url: typing.Optional[str] = None, **input_options: str) -> typing.Optional[bytes]:
    input_video = ffmpeg.input(input_video_url, **input_options)

    if input_audio_url is None:
        inputs = [input_video]
    else:
        input_audio = ffmpeg.input(input_audio_url, **input_options)
        inputs = [input_video, input_audio]

    if should_copy_video(input_video_url, **input_options):
        video_options = {'vcodec': 'copy'}
    else:
        video_options = {'vf': constants.SQUARE_PIXELS_FILTER}

    if should_copy_audio(input_audio_url or input_video_url, **input_options):
        audio_options = {'acodec': 'copy', 'bsf:a': 'aac_adtstoasc'}
    else:
        audio_options = {}

    output_options = {**video_options, **audio_options}
    mp4_bytes = create_mp4_bytes(inputs, **output_options)

    if 'vcodec' in video_options and len(mp4_bytes) > telegram.constants.FileSizeLimit.FILESIZE_UPLOAD:
        return create_mp4_bytes(inputs, vf=constants.SQUARE_PIXELS_FILTER, **audio_options)

    return mp4_bytes


def create_mp4_bytes(inputs: typing.List[ffmpeg.nodes.FilterableStream], **output_options: str) -> bytes:
    fragmented_mp4_bytes = (
        ffmpeg
            .output(*inputs, 'pipe:', format='mp4', movflags='frag_keyframe+delay_moov', strict='-2', **output_options)
            .global_args('-nostdin')
            .run(capture_stdout=True)
    )[0]

    return defragment_mp4(fragmented_mp4_bytes)


@log_ffmpeg_errors
def convert_to_rounded_video(input_video_url: typing.Optional[str]) -> typing.Optional[bytes]:
    # Copied from https://github.com/kkroening/ffmpeg-python/issues/184#issuecomment-504390452.

    ffmpeg_input = (
        ffmpeg
            .input(input_video_url, t=constants.MAX_ROUNDED_VIDEO_LENGTH)
    )
    ffmpeg_input_video = (
        ffmpeg_input
            .video
            .crop(
                constants.ROUNDED_VIDEO_CROP_OFFSET_PARAMS,
                constants.ROUNDED_VIDEO_CROP_OFFSET_PARAMS,
                constants.ROUNDED_VIDEO_CROP_SIZE_PARAMS,
                constants.ROUNDED_VIDEO_CROP_SIZE_PARAMS
            )
            .filter(
                'scale',
                constants.ROUNDED_VIDEO_SCALE_SIZE_PARAMS,
                constants.ROUNDED_VIDEO_SCALE_SIZE_PARAMS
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

    fragmented_mp4_bytes = ffmpeg_output.run(capture_stdout=True, cmd=['ffmpeg', '-nostdin'])[0]

    return defragment_mp4(fragmented_mp4_bytes)


@log_ffmpeg_errors
def convert_to_mp3(input_audio_url: typing.Optional[str]) -> typing.Optional[bytes]:
    return (
        ffmpeg
            .input(input_audio_url)
            .output('pipe:', format='mp3', strict='-2')
            .global_args('-nostdin')
            .run(capture_stdout=True)
    )[0]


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
