# Внешние компоненты

[Сobalt API](https://github.com/imputnet/cobalt) разработан imput и участниками проекта. Используется отдельный неизменённый образ ghcr.io/imputnet/cobalt:11 через HTTP. Исходники Cobalt и веб-клиент не включены в бот. Авторство и уведомления сохранены в образе upstream. Лицензия API — [GNU AGPL v3](https://github.com/imputnet/cobalt/blob/a636575b09de1fc55d9b8cd98cac88f5f2f16b42/api/LICENSE), локальная копия в COBALT-AGPL.txt.

Изучена версия 11.7.1, [исходный код](https://github.com/imputnet/cobalt/tree/a636575b09de1fc55d9b8cd98cac88f5f2f16b42/api/src), [контракт HTTP](https://github.com/imputnet/cobalt/blob/a636575b09de1fc55d9b8cd98cac88f5f2f16b42/docs/api.md), [параметры](https://github.com/imputnet/cobalt/blob/a636575b09de1fc55d9b8cd98cac88f5f2f16b42/docs/api-env-variables.md) и [развёртывание](https://github.com/imputnet/cobalt/blob/a636575b09de1fc55d9b8cd98cac88f5f2f16b42/docs/run-an-instance.md). При распространении образа сохраните уведомления и соответствующий исходный код фактической версии. Если вы изменили Cobalt, обозначьте изменения и предоставьте пользователям сетевого сервиса исходники изменённого компонента согласно AGPL.

[Telegram Bot API Server](https://github.com/tdlib/telegram-bot-api) запускается через [сторонний Docker-образ aiogram](https://github.com/aiogram/telegram-bot-api). [FFmpeg](https://ffmpeg.org/legal.html) устанавливается из пакетов Debian. Компоненты распространяются их авторами на условиях собственных лицензий.

[yt-dlp 2026.12.12](https://github.com/yt-dlp/yt-dlp/releases/tag/2026.12.12) устанавливается из PyPI в образ бота. См. [лицензию и уведомления проекта](https://github.com/yt-dlp/yt-dlp#license).
