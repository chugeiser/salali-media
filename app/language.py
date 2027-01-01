import re

from aiogram.methods import EditMessageText, SendMessage
from aiogram.types import InlineKeyboardMarkup

from .preferences import options

pairs = """Напиши название песни или исполнителя для поиска по каталогам. Для загрузки пришли ссылку на трек, видео или плейлист SoundCloud.|Search by song or artist across music catalogs. Send a track, video or SoundCloud playlist link to download.
Напиши название песни, пришли ссылку Яндекс Музыки или список до 50 строк в формате «Исполнитель — название».|Send a song title, a Yandex Music link or up to 50 lines of Artist — Title.
Пришлите ссылку на видео. Я проверю доступные разрешения.|Send a video link to check resolutions.
Быстрая загрузка по ссылке · выбери формат или «Спрашивать».|Quick download · choose a format or “Ask every time”.
Предпочтительное качество|Preferred quality
Спрашивать|Ask every time
Исходная дорожка — без перекодирования.|Original track without re-encoding.
Выберите формат. Скачивайте только с разрешения автора и площадки.|Choose a format. Only download with permission from the author and platform.
MP3 и M4A откроются в плеере. Остальные форматы придут файлами.|MP3 and M4A play in Telegram. Other formats are sent as files.
Выбери трек, чтобы открыть его в Apple Music.|Choose a track to open in Apple Music.
Выбери трек или скачай доступные оригиналы по очереди.|Choose a track or download available originals in order.
Очистить историю? Статистика и расход лимита сохранятся.|Clear history? Usage and statistics will be retained.
Активных загрузок нет.|No active downloads.
История пуста|History is empty
История|History
Плеер|Player
Музыка|Music
Видео|Video
Мои загрузки|My downloads
Ваши загрузки|Your downloads
Мой профиль|My profile
Настройки|Settings
Помощь|Help
Меню|Menu
Очистить историю|Clear history
Очистить|Clear
Главное меню|Main menu
Отмена|Cancel
Отменить|Cancel
Обновить|Refresh
Другой формат|Other format
Повторить|Retry
Ещё форматы|More formats
Исходная дорожка|Original track
Проверка ссылки|Checking link
Проверка источника|Checking source
Подготовка файла|Preparing file
Обработка файла|Processing file
Скачивание видео и звука|Downloading video and audio
Скачивание|Downloading
Отправка в Telegram|Sending to Telegram
Отправка|Sending
В очереди|Queued
Очередь|Queue
Готово|Done
Отменено|Cancelled
из кеша|from cache
Уже в кеше Telegram|Cached in Telegram
Авто · до|Auto · up to
MP4 · до|MP4 · up to
кбит/с|kbps
МиБ на файл|MiB per file
МиБ|MiB
КиБ|KiB
МБ|MB
До |Up to 
Назад|Back
Далее|Next
Скачать всё|Download all
Скачать первые 100|Download first 100
Треков в списке|Playlist tracks
Плейлист|Playlist
отправлено|sent
пропущено|skipped
Найдено треков|Tracks found
Нет доступных оригиналов CC0.|No CC0 originals available.
Пришли до 50 треков за раз.|Send up to 50 tracks at once.
Пришли ссылку на трек, альбом или плейлист Яндекс Музыки.|Send a Yandex Music track, album or playlist link.
Не удалось декодировать файл. Выбери другой формат.|Could not decode the file. Choose another format.
Выбери ролик|Choose a video
Скачать фото|Download photos
Фотоальбом|Photo album
Нет доступных роликов в плейлисте.|No available videos in this playlist.
Лимит входящего файла|Incoming file limit
Файл получен не полностью.|Incomplete file.
Пришли видео или аудиофайл.|Send a video or audio file.
Не удалось получить карточку трека. Пришли название.|Track info unavailable. Send the title.\nИщу по каталогам|Searching music catalogs
Ищу совпадение в каталоге CC0|Searching the CC0 catalog for this recording
Совпали исполнитель, название и длительность|Artist, title and duration matched
Однозначного совпадения в каталоге CC0 нет. Проверь другие результаты.|No unique match in the CC0 catalog. Try another result.
Недостаточно данных для сверки трека.|Insufficient track metadata.
Проверка уже выполняется.|Already checking.
Результаты устарели. Пришли название ещё раз.|Search expired. Send the title again.
Скачивание недоступно.|Download unavailable.
Не удалось проверить доступность файла.|Could not verify file availability.
Файл превышает лимит размера.|File exceeds the size limit.
Больше треков|More tracks
Файлов|Files
Получено|Received
Сегодня с резервом|Used incl. reservations
Осталось|Remaining
сброс 00:00 МСК|resets at midnight Moscow time
видео|video
аудио|audio
Файл|File
Ваш Telegram ID|Your Telegram ID
 из | of 
осталось|remaining
Площадка не разрешила получить файл.|The platform denied access.
Площадка временно ограничила запросы.|The platform temporarily limited requests.
Сервис временно недоступен.|Service temporarily unavailable.
Уже есть активная задача.|A job is already running.
Суточный лимит исчерпан.|Daily quota reached.
Файл больше не в кеше. Пришлите ссылку снова.|Cache expired. Send the link again.
Повторная отправка недоступна.|Resend unavailable.
Источник не ответил вовремя. Повторите попытку.|Source timed out. Try again.
Слишком часто. Подождите полминуты.|Too many requests. Wait 30 seconds.
Вставьте публичную ссылку, которая начинается с https://|Send a public link starting with https://"""
words = dict(line.split("|", 1) for line in pairs.splitlines())
pattern = re.compile("|".join(map(re.escape, sorted(words, key=len, reverse=True))))


def english(text):
    if text.startswith("Как скачать файл"):
        return "Add 0:10-0:30 after a link to trim it. YouTube playlists support individual video selection. Photo albums support up to 30 images. Send one public HTTPS link, choose a format and wait for your file. Only download with permission. Private media is unsupported.\n\n/status — current tasks\n/cancel — cancel\n/id — Telegram ID"
    text = pattern.sub(lambda m: words[m[0]], text)
    return (
        re.sub(r"(?<=\d) с\b", " s", text).replace(" мин ", " min ").replace("/с", "/s")
    )


async def translate(make_request, bot, method):
    if (
        isinstance(method, (SendMessage, EditMessageText))
        and isinstance(method.chat_id, int)
        and options(method.chat_id)["lang"] == "en"
    ):
        update = {"text": english(method.text)}
        kb = method.reply_markup
        if isinstance(kb, InlineKeyboardMarkup):
            update["reply_markup"] = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        b
                        if b.url
                        or (b.callback_data or "").startswith("set:")
                        and ":pick:" in b.callback_data
                        else b.model_copy(update={"text": english(b.text)})
                        for b in row
                    ]
                    for row in kb.inline_keyboard
                ]
            )
        method = method.model_copy(update=update)
    return await make_request(bot, method)
