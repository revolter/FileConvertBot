# -*- coding: utf-8 -*-

import asyncio
import io
import json
import typing

import httpx
import telegram.ext
import telegram.helpers
import tenacity

import constants
import memory_file_server
import utils


async def check_admin(bot: telegram.Bot, message: telegram.Message, admin_user_id: int) -> bool:
    user = message.from_user

    if user is None:
        return False

    if user.id != admin_user_id:
        await bot.send_message(message.chat_id, 'You are not allowed to use this command')

        return False

    return True


def is_dropped_download_error(error: BaseException) -> bool:
    return isinstance(error.__cause__, (httpx.ReadError, httpx.ReadTimeout, httpx.RemoteProtocolError))


@tenacity.retry(
    retry=tenacity.retry_if_exception(is_dropped_download_error),
    stop=tenacity.stop_after_attempt(4),
    reraise=True
)
async def download_file(file: telegram.File, output_bytes: io.BytesIO) -> None:
    await file.download_to_memory(out=output_bytes)


async def ensure_size_under_limit(size: int, limit: int, message: telegram.Message, context: telegram.ext.ContextTypes.DEFAULT_TYPE, file_reference_text='File') -> bool:
    if size <= limit:
        return True

    chat = message.chat
    chat_type = chat.type

    if chat_type == telegram.Chat.PRIVATE:
        message_id = message.message_id
        chat_id = chat.id

        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                f'{file_reference_text} size {utils.get_size_string_from_bytes(size)} '
                f'exceeds the maximum limit of {utils.get_size_string_from_bytes(limit)} '
                '(limit imposed by Telegram, not by this bot).'
            ),
            reply_to_message_id=message_id
        )

    return False


async def ensure_valid_converted_file(file_bytes: typing.Optional[bytes], message: telegram.Message, context: telegram.ext.ContextTypes.DEFAULT_TYPE) -> bool:
    if file_bytes is not None:
        return True

    chat = message.chat
    chat_type = chat.type

    if chat_type == telegram.Chat.PRIVATE:
        message_id = message.message_id
        chat_id = chat.id

        await context.bot.send_message(
            chat_id=chat_id,
            text='File could not be converted.',
            reply_to_message_id=message_id
        )

    return False


async def send_error_message(update: telegram.Update, context: telegram.ext.ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat

    if chat is None:
        return

    chat_type = chat.type

    if chat_type != telegram.Chat.PRIVATE:
        return

    message = update.effective_message

    if message is None:
        return

    message_id = message.message_id
    chat_id = chat.id

    try:
        await context.bot.send_message(
            chat_id=chat_id,
            text='Something went wrong. Please try again later.',
            reply_to_message_id=message_id
        )
    except telegram.error.TelegramError:
        pass


async def send_voice(bot: telegram.Bot, chat_id: int, message_id: int, output_bytes: io.BytesIO, caption: typing.Optional[str]) -> None:
    with await memory_file_server.serve_file(output_bytes) as memory_file_url:
        duration = await asyncio.to_thread(utils.get_duration, memory_file_url)

    try:
        await bot.send_voice(
            chat_id,
            output_bytes,
            duration=duration,
            caption=caption,
            reply_to_message_id=message_id,
            read_timeout=20,
            write_timeout=None
        )
    except telegram.error.BadRequest as error:
        if not await handle_voice_messages_forbidden_error(error, bot, chat_id, message_id):
            raise


def get_rounded_video_reply_markup(chat_type: str) -> typing.Optional[telegram.InlineKeyboardMarkup]:
    if chat_type != telegram.Chat.PRIVATE:
        return None

    button = telegram.InlineKeyboardButton('Rounded', callback_data=json.dumps({}))

    return telegram.InlineKeyboardMarkup([[button]])


def get_file_reply_markup() -> telegram.InlineKeyboardMarkup:
    button = telegram.InlineKeyboardButton('File', callback_data=json.dumps({'output_type': constants.OutputType.FILE}))

    return telegram.InlineKeyboardMarkup([[button]])


async def send_video(bot: telegram.Bot, chat_id: int, message_id: int, output_bytes: io.BytesIO, caption: typing.Optional[str], reply_markup: typing.Optional[telegram.InlineKeyboardMarkup]) -> None:
    with await memory_file_server.serve_file(output_bytes) as memory_file_url:
        duration = await asyncio.to_thread(utils.get_duration, memory_file_url)
        width, height = await asyncio.to_thread(utils.get_video_dimensions, memory_file_url)

    await bot.send_video(
        chat_id,
        output_bytes,
        duration=duration,
        width=width,
        height=height,
        caption=caption,
        supports_streaming=True,
        reply_to_message_id=message_id,
        reply_markup=reply_markup,
        read_timeout=20,
        write_timeout=None
    )


async def send_rounded_video(bot: telegram.Bot, chat_id: int, message_id: int, output_bytes: io.BytesIO, reply_markup: typing.Optional[telegram.InlineKeyboardMarkup] = None) -> None:
    with await memory_file_server.serve_file(output_bytes) as memory_file_url:
        duration = await asyncio.to_thread(utils.get_duration, memory_file_url)

    try:
        await bot.send_video_note(
            chat_id,
            output_bytes,
            duration=duration,
            reply_to_message_id=message_id,
            reply_markup=reply_markup,
            read_timeout=20,
            write_timeout=None
        )
    except telegram.error.BadRequest as error:
        if not await handle_voice_messages_forbidden_error(error, bot, chat_id, message_id):
            raise


async def handle_voice_messages_forbidden_error(error: telegram.error.BadRequest, bot: telegram.Bot, chat_id: int, message_id: int) -> bool:
    if 'voice_messages_forbidden' not in error.message.lower():
        return False

    await bot.send_message(
        chat_id=chat_id,
        text=(
            'Voice messages are disabled in your privacy settings, so the converted file can\'t be sent. '
            'Add this bot under "Always allow" in Settings > Privacy and Security > Voice Messages, '
            'then send the file again.'
        ),
        reply_to_message_id=message_id
    )

    return True


def escape_v2_markdown_text(text: str, entity_type: typing.Optional[str] = None) -> str:
    return telegram.helpers.escape_markdown(
        text=text,
        version=2,
        entity_type=entity_type
    )


def escape_v2_markdown_text_link(text: str, url: str) -> str:
    escaped_text = escape_v2_markdown_text(text)
    escaped_url = escape_v2_markdown_text(
        text=url,
        entity_type=telegram.MessageEntity.TEXT_LINK
    )

    return f'[{escaped_text}]({escaped_url})'


ESCAPED_FULL_STOP = escape_v2_markdown_text('.')
ESCAPED_VERTICAL_LINE = escape_v2_markdown_text('|')
