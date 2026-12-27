#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import asyncio
import configparser
import io
import json
import logging
import os
import sys
import typing

import ffmpeg
import httpx
import pdf2image
import PIL.Image
import PIL.ImageOps
import telegram.ext
import telegram.request
import telegram_utils
import yt_dlp

import constants
import custom_logger
import database
import memory_file_server
import utils

custom_logger.configure_root_logger()

database.run_migrations()

os.environ['PTB_TIMEDELTA'] = '1'

logger = logging.getLogger(__name__)

BOT_NAME: str
BOT_TOKEN: str

ADMIN_USER_ID: int

application: telegram.ext.Application

worker_semaphore: asyncio.Semaphore


async def create_or_update_user(bot: telegram.Bot, user: telegram.User) -> None:
    db_user = database.User.create_or_update_user(user.id, user.username)

    if db_user is not None:
        prefix = 'New user:'

        try:
            await bot.send_message(
                chat_id=ADMIN_USER_ID,
                text=(
                    f'{telegram_utils.escape_v2_markdown_text(prefix)} '
                    f'{db_user.get_markdown_description()}'
                ),
                parse_mode=telegram.constants.ParseMode.MARKDOWN_V2,
                disable_notification=True
            )
        except telegram.error.TelegramError as error:
            logger.error(f'Failed to send the new user message: {error}')


async def start_command_handler(update: telegram.Update, context: telegram.ext.ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message

    if message is None:
        return

    bot = context.bot

    chat_id = message.chat_id
    user = message.from_user

    if user is None:
        return

    await create_or_update_user(bot, user)

    await bot.send_message(chat_id, 'Send me a file to try to convert it to something better.')


async def logs_command_handler(update: telegram.Update, context: telegram.ext.ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message

    if message is None:
        return

    bot = context.bot

    chat_id = message.chat_id

    if not await telegram_utils.check_admin(bot, message, ADMIN_USER_ID):
        return

    try:
        await bot.send_document(chat_id, open('errors.log', 'rb'), read_timeout=20, write_timeout=None)
    except telegram.error.TelegramError:
        await bot.send_message(chat_id, 'Log is empty')


async def users_command_handler(update: telegram.Update, context: telegram.ext.ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message

    if message is None:
        return

    bot = context.bot

    chat_id = message.chat_id

    if not await telegram_utils.check_admin(bot, message, ADMIN_USER_ID):
        return

    args = context.args or []

    await bot.send_message(
        chat_id=chat_id,
        text=database.User.get_users_table('updated' in args),
        parse_mode=telegram.constants.ParseMode.MARKDOWN_V2
    )


async def message_file_handler(update: telegram.Update, context: telegram.ext.ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message

    if message is None:
        return

    await convert_file(message, context)


async def convert_file(message: telegram.Message, context: telegram.ext.ContextTypes.DEFAULT_TYPE, should_send_as_plain_file: bool = False) -> None:
    chat = message.chat
    chat_type = chat.type
    bot = context.bot

    if cli_args.debug and not await telegram_utils.check_admin(bot, message, ADMIN_USER_ID):
        return

    message_id = message.message_id
    chat_id = chat.id
    attachment = message.effective_attachment

    if attachment is None:
        return

    if isinstance(attachment, tuple):
        if chat_type != telegram.Chat.PRIVATE:
            return

        effective_attachment = max(attachment, key=lambda photo_size: photo_size.width * photo_size.height)
    else:
        effective_attachment = attachment

    if not isinstance(effective_attachment, (
        telegram.Audio,
        telegram.Document,
        telegram.Voice,
        telegram.Video,
        telegram.VideoNote,
        telegram.PhotoSize,
        telegram.Sticker
    )):
        return

    should_skip_conversion = isinstance(effective_attachment, (telegram.Video, telegram.VideoNote, telegram.PhotoSize))

    file_size = effective_attachment.file_size

    if file_size is None:
        return

    if not await telegram_utils.ensure_size_under_limit(file_size, telegram.constants.FileSizeLimit.FILESIZE_DOWNLOAD, message, context):
        return

    user = message.from_user

    input_file_id = effective_attachment.file_id
    input_file_name = None

    if isinstance(effective_attachment, (telegram.Audio, telegram.Document, telegram.Video)):
        input_file_name = effective_attachment.file_name

        if input_file_name is None and isinstance(effective_attachment, telegram.Audio):
            input_file_name = effective_attachment.title

    if user is not None:
        await create_or_update_user(bot, user)

    if chat_type == telegram.Chat.PRIVATE:
        await bot.send_chat_action(chat_id, telegram.constants.ChatAction.TYPING)

    input_file = await bot.get_file(input_file_id)
    input_file_url = input_file.file_path

    with (
        io.BytesIO() as input_file_bytes,
        await memory_file_server.serve_file(input_file_bytes) as memory_file_url,
        io.BytesIO() as output_bytes
    ):
        await telegram_utils.download_file(input_file, input_file_bytes)

        probe = None

        try:
            probe = await asyncio.to_thread(ffmpeg.probe, memory_file_url)
        except ffmpeg.Error:
            pass

        output_type = constants.OutputType.NONE
        caption = None
        invalid_format = None

        if isinstance(effective_attachment, telegram.Voice):
            output_type = constants.OutputType.FILE

            mp3_bytes = await asyncio.to_thread(utils.convert_to_mp3, memory_file_url)

            if not await telegram_utils.ensure_valid_converted_file(
                file_bytes=mp3_bytes,
                message=message,
                context=context
            ):
                return

            if mp3_bytes is not None:
                output_bytes.write(mp3_bytes)

            output_bytes.name = 'voice.mp3'
        elif should_skip_conversion:
            output_type = constants.OutputType.FILE

            output_bytes.write(input_file_bytes.getvalue())

            if input_file_name is not None:
                output_bytes.name = input_file_name
            else:
                match effective_attachment:
                    case telegram.Video():
                        input_file_base_name = 'video'
                    case telegram.VideoNote():
                        input_file_base_name = 'rounded_video'
                    case telegram.PhotoSize():
                        input_file_base_name = 'photo'
                    case _:
                        input_file_base_name = 'media'

                input_file_extension = os.path.splitext(input_file_url or '')[1]

                output_bytes.name = f'{input_file_base_name}{input_file_extension}'
        elif isinstance(effective_attachment, telegram.Sticker):
            try:
                image: PIL.Image.Image = await asyncio.to_thread(PIL.Image.open, input_file_bytes)

                with io.BytesIO() as image_bytes:
                    await asyncio.to_thread(image.save, image_bytes, format='PNG')

                    output_bytes.write(image_bytes.getvalue())

                    output_type = constants.OutputType.PHOTO

                    sticker = message['sticker']
                    emoji = sticker['emoji']
                    set_name = sticker['set_name']

                    caption = f'Sticker for the emoji "{emoji}" from the set "{set_name}"'
            except Exception as error:
                logger.error(f'PIL error: {error}')
        else:
            if probe:
                for stream in probe['streams']:
                    codec_name = stream.get('codec_name')

                    if codec_name is not None:
                        invalid_format = codec_name

                    if codec_name in constants.VIDEO_CODEC_NAMES:
                        output_type = constants.OutputType.VIDEO

                        mp4_bytes = await asyncio.to_thread(utils.convert_to_mp4, memory_file_url)

                        if not await telegram_utils.ensure_valid_converted_file(
                            file_bytes=mp4_bytes,
                            message=message,
                            context=context
                        ):
                            return

                        if mp4_bytes is not None:
                            output_bytes.write(mp4_bytes)

                        break

                    continue

                if output_type == constants.OutputType.NONE:
                    for stream in probe['streams']:
                        codec_name = stream.get('codec_name')

                        if codec_name is not None:
                            invalid_format = codec_name

                        if codec_name in constants.AUDIO_CODEC_NAMES or (
                            codec_name == 'opus' and
                            await asyncio.to_thread(utils.should_convert_opus, memory_file_url, file_size)
                        ):
                            output_type = constants.OutputType.AUDIO

                            opus_bytes = await asyncio.to_thread(utils.convert_to_opus, memory_file_url)

                            if not await telegram_utils.ensure_valid_converted_file(
                                file_bytes=opus_bytes,
                                message=message,
                                context=context
                            ):
                                return

                            if opus_bytes is not None:
                                output_bytes.write(opus_bytes)

                            break
                        elif codec_name == 'opus':
                            output_bytes.write(input_file_bytes.getvalue())

                            output_type = constants.OutputType.AUDIO

                            break

                        continue

        if output_type == constants.OutputType.NONE:
            try:
                pdf_bytes = input_file_bytes.getvalue()
                size = await asyncio.to_thread(utils.get_pdf_page_render_size, pdf_bytes)

                images = await asyncio.to_thread(
                    pdf2image.convert_from_bytes,
                    pdf_bytes,
                    dpi=constants.PDF_RENDER_DPI,
                    first_page=1,
                    last_page=1,
                    size=size
                )
                image = images[0]

                with io.BytesIO() as image_bytes:
                    await asyncio.to_thread(image.save, image_bytes, format='PNG')

                    output_bytes.write(image_bytes.getvalue())

                    if utils.fits_photo_limits(image.width, image.height):
                        output_type = constants.OutputType.PHOTO
                    else:
                        output_type = constants.OutputType.FILE

                        if input_file_name is not None:
                            output_bytes.name = f'{os.path.splitext(input_file_name)[0]}.png'
                        else:
                            output_bytes.name = 'page_1.png'
            except Exception as error:
                logger.error(f'pdf2image error: {error}')

            if output_type == constants.OutputType.NONE:
                try:
                    image = await asyncio.to_thread(PIL.Image.open, input_file_bytes)

                    # The EXIF orientation isn't kept in the sticker, so the pixels are
                    # rotated instead.
                    await asyncio.to_thread(PIL.ImageOps.exif_transpose, image, in_place=True)

                    with io.BytesIO() as image_bytes:
                        await asyncio.to_thread(image.save, image_bytes, format='WEBP')

                        output_bytes.write(image_bytes.getvalue())

                        output_type = constants.OutputType.STICKER
                except Exception as error:
                    logger.error(f'PIL error: {error}')

        if output_type == constants.OutputType.NONE:
            if chat_type == telegram.Chat.PRIVATE:
                if invalid_format is None and input_file_url is not None:
                    parts = os.path.splitext(input_file_url)

                    if parts is not None and len(parts) >= 2:
                        extension = parts[1]

                        if extension is not None:
                            invalid_format = extension[1:]

                await bot.send_message(
                    chat_id=chat_id,
                    text=f'File type "{invalid_format}" is not yet supported.',
                    reply_to_message_id=message_id
                )

            return

        output_bytes.seek(0)

        output_file_size = output_bytes.getbuffer().nbytes

        if caption is None and input_file_name is not None:
            caption = input_file_name[:telegram.constants.MessageLimit.CAPTION_LENGTH]

        if output_type == constants.OutputType.AUDIO:
            if not await telegram_utils.ensure_size_under_limit(output_file_size, telegram.constants.FileSizeLimit.FILESIZE_UPLOAD, message, context, file_reference_text='Converted file'):
                return

            await bot.send_chat_action(chat_id, telegram.constants.ChatAction.UPLOAD_VOICE)

            await telegram_utils.send_voice(bot, chat_id, message_id, output_bytes, caption)

            return
        elif output_type == constants.OutputType.VIDEO:
            if not await telegram_utils.ensure_size_under_limit(output_file_size, telegram.constants.FileSizeLimit.FILESIZE_UPLOAD, message, context, file_reference_text='Converted file'):
                return

            await bot.send_chat_action(chat_id, telegram.constants.ChatAction.UPLOAD_VIDEO)

            await telegram_utils.send_video(bot, chat_id, message_id, output_bytes, caption, telegram_utils.get_rounded_video_reply_markup(chat_type))

            return
        elif output_type == constants.OutputType.PHOTO:
            if not await telegram_utils.ensure_size_under_limit(output_file_size, telegram.constants.FileSizeLimit.PHOTOSIZE_UPLOAD, message, context, file_reference_text='Converted file'):
                return

            await bot.send_photo(
                chat_id,
                output_bytes,
                caption=caption,
                reply_to_message_id=message_id,
                read_timeout=20,
                write_timeout=None
            )

            return
        elif output_type == constants.OutputType.STICKER:
            await bot.send_sticker(
                chat_id,
                output_bytes,
                reply_to_message_id=message_id,
                read_timeout=20,
                write_timeout=None
            )

            return
        elif output_type == constants.OutputType.FILE:
            if not await telegram_utils.ensure_size_under_limit(output_file_size, telegram.constants.FileSizeLimit.FILESIZE_UPLOAD, message, context, file_reference_text='Converted file'):
                return

            await bot.send_chat_action(chat_id, telegram.constants.ChatAction.UPLOAD_DOCUMENT)

            should_have_file_button = isinstance(effective_attachment, telegram.Voice) and not should_send_as_plain_file

            await bot.send_document(
                chat_id,
                output_bytes,
                disable_content_type_detection=should_skip_conversion or should_send_as_plain_file,
                reply_to_message_id=message_id,
                reply_markup=telegram_utils.get_file_reply_markup() if should_have_file_button else None,
                read_timeout=20,
                write_timeout=None
            )

            return

    if chat_type == telegram.Chat.PRIVATE:
        await bot.send_message(
            chat_id,
            'File type is not yet supported.',
            reply_to_message_id=message_id
        )


async def get_video_file(message: telegram.Message, context: telegram.ext.ContextTypes.DEFAULT_TYPE) -> typing.Optional[telegram.File]:
    chat = message.chat
    chat_type = chat.type
    bot = context.bot

    if chat_type != telegram.Chat.PRIVATE:
        return None

    if cli_args.debug and not await telegram_utils.check_admin(bot, message, ADMIN_USER_ID):
        return None

    chat_id = chat.id
    attachment = message.video or message.video_note

    if attachment is None:
        return None

    file_size = attachment.file_size

    if file_size is not None and not await telegram_utils.ensure_size_under_limit(file_size, telegram.constants.FileSizeLimit.FILESIZE_DOWNLOAD, message, context):
        return None

    user = message.from_user

    input_file_id = attachment.file_id

    if user is not None:
        await create_or_update_user(bot, user)

    await bot.send_chat_action(chat_id, telegram.constants.ChatAction.TYPING)

    return await bot.get_file(input_file_id)


async def message_video_handler(update: telegram.Update, context: telegram.ext.ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message

    if message is None:
        return

    chat = update.effective_chat

    if chat is None:
        return

    input_file = await get_video_file(message, context)

    if input_file is None:
        return

    bot = context.bot

    message_id = message.message_id
    chat_id = chat.id
    input_file_url = input_file.file_path

    with (
        io.BytesIO() as input_file_bytes,
        await memory_file_server.serve_file(input_file_bytes) as memory_file_url,
        io.BytesIO() as output_bytes
    ):
        await telegram_utils.download_file(input_file, input_file_bytes)

        probe = None

        try:
            probe = await asyncio.to_thread(ffmpeg.probe, memory_file_url)
        except ffmpeg.Error:
            pass

        output_type = constants.OutputType.NONE

        invalid_format = None

        if probe:
            for stream in probe['streams']:
                codec_name = stream.get('codec_name')

                if codec_name is not None:
                    invalid_format = codec_name

                if codec_name in constants.VIDEO_CODEC_NAMES:
                    output_type = constants.OutputType.ROUNDED_VIDEO

                    mp4_bytes = await asyncio.to_thread(utils.convert_to_rounded_video, memory_file_url)

                    if not await telegram_utils.ensure_valid_converted_file(
                        file_bytes=mp4_bytes,
                        message=message,
                        context=context
                    ):
                        return

                    if mp4_bytes is not None:
                        output_bytes.write(mp4_bytes)

                    break

                continue

        if output_type == constants.OutputType.NONE:
            if invalid_format is None and input_file_url is not None:
                parts = os.path.splitext(input_file_url)

                if parts is not None and len(parts) >= 2:
                    extension = parts[1]

                    if extension is not None:
                        invalid_format = extension[1:]

            await bot.send_message(
                chat_id=chat_id,
                text=f'File type "{invalid_format}" is not yet supported.',
                reply_to_message_id=message_id
            )

            return

        output_bytes.seek(0)

        output_file_size = output_bytes.getbuffer().nbytes

        if output_type == constants.OutputType.ROUNDED_VIDEO:
            if not await telegram_utils.ensure_size_under_limit(output_file_size, constants.MAX_ROUNDED_VIDEO_FILE_SIZE, message, context, file_reference_text='Converted file'):
                return

            await bot.send_chat_action(chat_id, telegram.constants.ChatAction.UPLOAD_VIDEO)

            await telegram_utils.send_rounded_video(bot, chat_id, message_id, output_bytes, telegram_utils.get_file_reply_markup())

            return

    await bot.send_message(
        chat_id,
        'File type is not yet supported.',
        reply_to_message_id=message_id
    )


async def message_rounded_video_handler(update: telegram.Update, context: telegram.ext.ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message

    if message is None:
        return

    chat = update.effective_chat

    if chat is None:
        return

    input_file = await get_video_file(message, context)

    if input_file is None:
        return

    bot = context.bot

    message_id = message.message_id
    chat_id = chat.id

    with io.BytesIO() as output_bytes:
        await telegram_utils.download_file(input_file, output_bytes)

        output_bytes.seek(0)

        await bot.send_chat_action(chat_id, telegram.constants.ChatAction.UPLOAD_VIDEO)

        await telegram_utils.send_video(bot, chat_id, message_id, output_bytes, None, telegram_utils.get_file_reply_markup())


async def message_text_handler(update: telegram.Update, context: telegram.ext.ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message

    if message is None:
        return

    chat = update.effective_chat

    if chat is None:
        return

    chat_type = chat.type
    bot = context.bot

    message_id = message.message_id
    chat_id = chat.id
    user = message.from_user
    entities = message.parse_entities()

    valid_entities = {
        entity: text for entity, text in entities.items() if entity.type in [telegram.MessageEntity.URL, telegram.MessageEntity.TEXT_LINK]
    }
    entity, text = next(iter(valid_entities.items()))

    if entity is None:
        return

    input_link = entity.url

    if input_link is None:
        input_link = text

    if chat_type != telegram.Chat.PRIVATE and not utils.should_convert_link_in_group(input_link):
        return

    if cli_args.debug and not await telegram_utils.check_admin(bot, message, ADMIN_USER_ID):
        return

    if user is not None:
        await create_or_update_user(bot, user)

    if chat_type == telegram.Chat.PRIVATE:
        await bot.send_chat_action(chat_id, telegram.constants.ChatAction.TYPING)

    with io.BytesIO() as output_bytes:
        caption = None
        video_url = None
        audio_url = None
        error_text = None
        input_options: typing.Dict[str, str] = {}

        try:
            yt_dl_options = {
                'logger': logger,
                'no_color': True,
                'noplaylist': True,
                'playlist_items': '1'
            }

            with yt_dlp.YoutubeDL(yt_dl_options) as yt_dl:
                video_info = await asyncio.to_thread(yt_dl.extract_info, input_link, download=False)
                input_options = utils.get_link_input_options(yt_dl)

            if 'entries' in video_info:
                video = video_info['entries'][0]
            else:
                video = video_info

            if 'title' in video:
                caption = video['title']
            else:
                caption = input_link

            file_size = None

            if 'requested_formats' in video:
                requested_formats = video['requested_formats']

                video_data = list(filter(lambda requested_format: requested_format.get('vcodec') != 'none', requested_formats))[0]
                audio_data = list(filter(lambda requested_format: requested_format.get('acodec') != 'none', requested_formats))[0]

                if 'filesize' in video_data:
                    file_size = video_data['filesize']

                video_url = video_data['url']
                audio_url = audio_data['url']

                if file_size is None:
                    file_size = await asyncio.to_thread(utils.get_file_size, video_data, **input_options)
            elif 'url' in video:
                video_url = video['url']
                file_size = await asyncio.to_thread(utils.get_file_size, video, **input_options)

            if file_size is not None:
                if not await telegram_utils.ensure_size_under_limit(file_size, telegram.constants.FileSizeLimit.FILESIZE_UPLOAD, message, context):
                    return

        except Exception as error:
            error_text = str(error)

            logger.error(f'youtube-dl error: {error_text}')

        if caption is None or video_url is None:
            if chat_type == telegram.Chat.PRIVATE:
                # YouTube asks some servers to "Sign in to confirm you're not a
                # bot", instead of sending them the video.
                if error_text is not None and 'not a bot' in error_text:
                    reply_text = 'YouTube blocked the bot from getting this video.'
                else:
                    reply_text = 'No video found on this link.'

                await bot.send_message(
                    chat_id,
                    reply_text,
                    link_preview_options=telegram.LinkPreviewOptions(is_disabled=True),
                    reply_to_message_id=message_id
                )

            return

        mp4_bytes = await asyncio.to_thread(utils.convert_to_mp4, video_url, audio_url, **input_options)

        if not await telegram_utils.ensure_valid_converted_file(
            file_bytes=mp4_bytes,
            message=message,
            context=context
        ):
            return

        if mp4_bytes is not None:
            output_bytes.write(mp4_bytes)

        output_bytes.seek(0)

        output_file_size = output_bytes.getbuffer().nbytes

        if not await telegram_utils.ensure_size_under_limit(output_file_size, telegram.constants.FileSizeLimit.FILESIZE_UPLOAD, message, context, file_reference_text='Converted file'):
            return

        if caption is not None:
            caption = caption[:telegram.constants.MessageLimit.CAPTION_LENGTH]

        await telegram_utils.send_video(bot, chat_id, message_id, output_bytes, caption, telegram_utils.get_rounded_video_reply_markup(chat_type))


async def message_answer_handler(update: telegram.Update, context: telegram.ext.ContextTypes.DEFAULT_TYPE) -> None:
    callback_query = update.callback_query

    if callback_query is None:
        return

    raw_callback_data = callback_query.data

    if raw_callback_data is None:
        return

    callback_data = json.loads(raw_callback_data)

    if callback_data is None:
        return

    output_type = callback_data.get('output_type')

    if output_type == constants.OutputType.FILE:
        answer_text = 'Sending the file…'
    else:
        answer_text = 'Converting…'

    try:
        await callback_query.answer(answer_text)
    except telegram.error.TelegramError as error:
        logger.error(f'Failed to answer the button tap: {error}')

    async with worker_semaphore:
        if output_type == constants.OutputType.FILE:
            await send_plain_file(context, callback_query)
        else:
            await convert_to_rounded_video(update, context)


async def send_plain_file(context: telegram.ext.ContextTypes.DEFAULT_TYPE, callback_query: telegram.CallbackQuery) -> None:
    message = callback_query.message

    if not isinstance(message, telegram.Message):
        return

    replied_message = message.reply_to_message

    if replied_message is None:
        return

    await convert_file(replied_message, context, should_send_as_plain_file=True)


async def convert_to_rounded_video(update: telegram.Update, context: telegram.ext.ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message

    if message is None:
        return

    chat = update.effective_chat

    if chat is None:
        return

    chat_type = chat.type
    bot = context.bot

    attachment = message.effective_attachment

    if attachment is None:
        return

    if not isinstance(attachment, telegram.Video):
        return

    file_size = attachment.file_size

    if file_size is not None and not await telegram_utils.ensure_size_under_limit(file_size, telegram.constants.FileSizeLimit.FILESIZE_DOWNLOAD, message, context):
        return

    attachment_file_id = attachment.file_id

    message_id = message.message_id
    chat_id = chat.id

    user = update.effective_user

    if user is not None:
        await create_or_update_user(bot, user)

    if chat_type == telegram.Chat.PRIVATE:
        await bot.send_chat_action(chat_id, telegram.constants.ChatAction.TYPING)

    input_file = await bot.get_file(attachment_file_id)
    input_file_url = input_file.file_path

    with (
        io.BytesIO() as input_file_bytes,
        await memory_file_server.serve_file(input_file_bytes) as memory_file_url,
        io.BytesIO() as output_bytes
    ):
        await telegram_utils.download_file(input_file, input_file_bytes)

        probe = None

        try:
            probe = await asyncio.to_thread(ffmpeg.probe, memory_file_url)
        except ffmpeg.Error:
            pass

        output_type = constants.OutputType.NONE

        invalid_format = None

        if probe:
            for stream in probe['streams']:
                codec_name = stream.get('codec_name')

                if codec_name is not None:
                    invalid_format = codec_name

                if codec_name in constants.VIDEO_CODEC_NAMES:
                    output_type = constants.OutputType.ROUNDED_VIDEO

                    mp4_bytes = await asyncio.to_thread(utils.convert_to_rounded_video, memory_file_url)

                    if not await telegram_utils.ensure_valid_converted_file(
                        file_bytes=mp4_bytes,
                        message=message,
                        context=context
                    ):
                        return

                    if mp4_bytes is not None:
                        output_bytes.write(mp4_bytes)

                    break

                continue

        if output_type == constants.OutputType.NONE:
            if chat_type == telegram.Chat.PRIVATE:
                if invalid_format is None and input_file_url is not None:
                    parts = os.path.splitext(input_file_url)

                    if parts is not None and len(parts) >= 2:
                        extension = parts[1]

                        if extension is not None:
                            invalid_format = extension[1:]

                await bot.send_message(
                    chat_id=chat_id,
                    text=f'File type "{invalid_format}" is not yet supported.',
                    reply_to_message_id=message_id
                )

            return

        output_bytes.seek(0)

        output_file_size = output_bytes.getbuffer().nbytes

        if output_type == constants.OutputType.ROUNDED_VIDEO:
            if not await telegram_utils.ensure_size_under_limit(output_file_size, constants.MAX_ROUNDED_VIDEO_FILE_SIZE, message, context, file_reference_text='Converted file'):
                return

            await bot.send_chat_action(chat_id, telegram.constants.ChatAction.UPLOAD_VIDEO)

            await telegram_utils.send_rounded_video(bot, chat_id, message_id, output_bytes)

            return

    if chat_type == telegram.Chat.PRIVATE:
        await bot.send_message(
            chat_id,
            'File type is not yet supported.',
            reply_to_message_id=message_id
        )


async def error_handler(update: object, context: telegram.ext.ContextTypes.DEFAULT_TYPE) -> None:
    update_str = update.to_dict() if isinstance(update, telegram.Update) else str(update)

    logger.error(f'Update "{json.dumps(update_str, indent=4, ensure_ascii=False)}" caused error "{context.error}"')

    if isinstance(update, telegram.Update):
        await telegram_utils.send_error_message(update, context)


def with_worker_limit(callback: typing.Callable[[telegram.Update, telegram.ext.ContextTypes.DEFAULT_TYPE], typing.Awaitable[None]]) -> typing.Callable[[telegram.Update, telegram.ext.ContextTypes.DEFAULT_TYPE], typing.Awaitable[None]]:
    async def limited_callback(update: telegram.Update, context: telegram.ext.ContextTypes.DEFAULT_TYPE) -> None:
        async with worker_semaphore:
            await callback(update, context)

    return limited_callback


async def post_init(application: telegram.ext.Application) -> None:
    global worker_semaphore
    worker_semaphore = asyncio.Semaphore(4)

    logger.info('Bot started. Press Ctrl-C to stop.')

    try:
        await application.bot.send_message(ADMIN_USER_ID, 'Bot has started')
    except telegram.error.TelegramError as error:
        logger.error(f'Failed to send the startup message: {error}')


def main() -> None:
    message_file_filters = (
        (
            telegram.ext.filters.AUDIO |
            telegram.ext.filters.Document.ALL |
            telegram.ext.filters.PHOTO
        ) & (
            ~ telegram.ext.filters.ANIMATION
        )
    ) | (
        telegram.ext.filters.ChatType.PRIVATE & (
            telegram.ext.filters.VOICE |
            telegram.ext.filters.Sticker.ALL
        )
    )

    message_text_filters = (
        (
            telegram.ext.filters.ChatType.PRIVATE |
            telegram.ext.filters.ChatType.GROUPS
        ) & (
            telegram.ext.filters.TEXT & (
                telegram.ext.filters.Entity(telegram.MessageEntity.URL) |
                telegram.ext.filters.Entity(telegram.MessageEntity.TEXT_LINK)
            )
        )
    )

    video_filter = telegram.ext.filters.VIDEO
    rounded_video_filter = telegram.ext.filters.VIDEO_NOTE

    application.add_handler(telegram.ext.CommandHandler('start', start_command_handler))

    application.add_handler(telegram.ext.CommandHandler('logs', logs_command_handler))
    application.add_handler(telegram.ext.CommandHandler('users', users_command_handler))

    application.add_handler(telegram.ext.MessageHandler(message_file_filters, with_worker_limit(message_file_handler)))
    application.add_handler(telegram.ext.MessageHandler(video_filter, with_worker_limit(message_video_handler)))
    application.add_handler(telegram.ext.MessageHandler(rounded_video_filter, with_worker_limit(message_rounded_video_handler)))
    application.add_handler(telegram.ext.MessageHandler(message_text_filters, with_worker_limit(message_text_handler)))
    application.add_handler(telegram.ext.CallbackQueryHandler(message_answer_handler))

    application.add_error_handler(error_handler)

    if cli_args.debug:
        logger.info('Started polling')

        application.run_polling()
    else:
        if cli_args.server and not cli_args.polling:
            logger.info('Started webhook')

            if config:
                webhook = config['Webhook']

                port = int(webhook['Port'])
                key = webhook['Key']
                cert = webhook['Cert']
                url = webhook['Url'] + BOT_TOKEN

                application.run_webhook(
                    listen='0.0.0.0',
                    port=port,
                    url_path=BOT_TOKEN,
                    key=key,
                    cert=cert,
                    webhook_url=url
                )
            else:
                logger.error('Missing bot webhook config')

                return
        else:
            logger.info('Started polling')

            application.run_polling()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()

    parser.add_argument('-d', '--debug', action='store_true')

    parser.add_argument('-p', '--polling', action='store_true')
    parser.add_argument('-s', '--server', action='store_true')

    cli_args = parser.parse_args()

    if cli_args.debug:
        logger.info('Debug')

    config = None

    try:
        config = configparser.ConfigParser()

        config.read('config.cfg')

        BOT_NAME = config.get('Telegram', 'Name' if cli_args.server else 'TestName')
        BOT_TOKEN = config.get('Telegram', 'Key' if cli_args.server else 'TestKey')
    except configparser.Error as config_error:
        logger.error(f'Config error: {config_error}')

        sys.exit(1)

    if not BOT_TOKEN:
        logger.error('Missing bot token')

        sys.exit(2)

    application = (
        telegram.ext.Application.builder()
        .token(BOT_TOKEN)
        .defaults(telegram.ext.Defaults(block=False))
        .request(telegram.request.HTTPXRequest(
            read_timeout=20,
            httpx_kwargs={
                'transport': httpx.AsyncHTTPTransport(
                    limits=httpx.Limits(max_connections=8),
                    retries=3
                )
            }
        ))
        .post_init(post_init)
        .build()
    )

    try:
        ADMIN_USER_ID = config.getint('Telegram', 'Admin')
    except configparser.Error as config_error:
        logger.warning(f'Config error: {config_error}')

    main()
