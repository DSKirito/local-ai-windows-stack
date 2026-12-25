# Локальный ИИ на Windows

Сборка для Windows, которая ставит в папку `C:\AI` локальный чат с нейросетями: Open WebUI и SearXNG в Docker, диспетчер `llama-swap` и два движка, Basalt (модели `.basalt`) и `llama-server` из llama.cpp (модели `.gguf`). Модель выбирается в выпадающем списке прямо в чате, `llama-swap` сам выгружает предыдущую из видеопамяти и запускает нужный движок. Отдельные батники под каждую модель не нужны.

Установка запускается двойным кликом по `Install.bat`, работа начинается с `C:\AI\Start-AI.bat`.

## Быстрый старт

Что нужно заранее:

- Docker Desktop. Через него работают Open WebUI и SearXNG, а сам Docker использует WSL 2. Поставить можно командой `winget install -e --id Docker.DockerDesktop` или с https://www.docker.com/products/docker-desktop/. Если хотите держать Docker внутри `C:\AI`, запускайте установщик с параметром `--installation-dir=C:\AI\Docker`.
- Python 3.11 или новее (`winget install -e --id Python.Python.3.11`). Без него встанет только база, а инструменты, голос и ComfyUI нет.
- Свежий драйвер видеокарты.
- По желанию: Git, .NET SDK (для сборки `.exe` на C#) и Node.js (для сайтов на React/Vite).

Для WSL 2 в BIOS/UEFI должна быть включена виртуализация: SVM Mode на AMD или Intel VT-x на Intel. Проверить можно в Диспетчере задач, вкладка «Производительность», раздел «ЦП». Если WSL 2 включается впервые, после установки Docker компьютер нужно перезагрузить.

Установка:

1. Скачайте репозиторий: **Code → Download ZIP** на странице GitHub, либо `git clone https://github.com/DSKirito/local-ai-windows-stack.git`.
2. Распакуйте архив в папку без кириллицы и пробелов, не внутри OneDrive. Подойдёт, например, `C:\Temp\local-ai`.
3. Дважды кликните `Install.bat`. Если появится синее окно SmartScreen, нажмите «Подробнее», затем «Выполнить в любом случае».
4. В меню выберите набор модулей. Enter означает рекомендуемый набор: база плюс инструменты, браузер и медиа, голос, без ComfyUI.
5. В конце установщик спросит, скачать ли модель сейчас. Можно выбрать её сразу или сделать это позже.

То же самое из PowerShell, с параметрами или без:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
Install.bat -Preset Full
```

Установщик перед началом проверяет Docker, WSL 2, видеокарту и свободное место. Если Docker не найден, он предложит поставить его через winget. Даже если Docker ещё не установлен или не запущен, остальная часть `C:\AI` всё равно установится. Повторный запуск `Install.bat` безопасен: уже установленное не перекачивается, модели не удаляются, а недостающий модуль можно добавить в любой момент.

Запуск и остановка:

- `C:\AI\Start-AI.bat` поднимает Docker, контейнеры, `llama-swap` и установленные модули, потом открывает http://localhost:3000. При первом запуске Docker скачивает образы Open WebUI и SearXNG (около 3–4 ГБ), это занимает 1–3 минуты. Не закрывайте окно, пока не откроется браузер.
- При первом входе Open WebUI попросит создать учётную запись администратора. Она хранится только на вашем компьютере.
- `C:\AI\Stop-AI.bat` останавливает всё и освобождает видеопамять. Docker Desktop остаётся запущенным.
- Первый ответ после выбора модели занимает 5–15 секунд, пока модель грузится в видеопамять. Дальше ответы идут сразу.

Порты `3000`, `8080`, `8085`, `8086`, `8087`, `8088` и `8188` должны быть свободны. Брандмауэр Windows может один раз спросить разрешение для `llama-swap.exe` или `python.exe`, разрешите его для частных сетей.

## Железо

Проверялось на Windows 11. Для комфортной работы нужно от 32 ГБ оперативной памяти и от 60 ГБ на диске.

| Видеокарта | Что работает |
|---|---|
| NVIDIA RTX 50xx | Всё, включая Basalt. Модели `.basalt` (NVFP4) на этих картах самые быстрые, и Qwen4 на Basalt понимает фото и видео |
| NVIDIA RTX 30/40 | Basalt не запустится, он рассчитан только на RTX 50xx (Blackwell, CUDA 13). Используйте `llama-server` и модели `.gguf` |
| AMD Radeon | То же, что RTX 30/40, но `llama-server` нужно заменить на сборку с Vulkan (см. ниже) |
| Ноутбук со встроенной графикой Intel/AMD | Только `llama-server` с Vulkan и `.gguf`. При 16 ГБ ОЗУ берите модели до 8–9B, при 32+ ГБ ОЗУ пойдёт Qwen4-35B-A3B в GGUF |
| Windows on Arm, NVIDIA N1X (Blackwell, `sm_121`) | У Basalt есть официальная сборка `windows-arm64` |

Зрение Basalt включается параметром `--vision dynamic`, с которым `sync-models.ps1` запускает движок. Для него нужны общие библиотеки FFmpeg 9.1 в `C:\AI\Engines\Basalt\bin\`, установщик кладёт их туда сам. Чтобы разобрать картинку или видео, выберите модель Qwen4 и перетащите файл в чат.

### AMD

Установщик скачивает llama.cpp в варианте для NVIDIA (CUDA). На AMD такая сборка считает на процессоре, поэтому её надо заменить:

1. Поставьте свежий драйвер AMD Adrenalin, Vulkan в нём уже есть.
2. Со страницы https://github.com/ggml-org/llama.cpp/releases скачайте `llama-bXXXXX-bin-win-vulkan-x64.zip`.
3. Распакуйте его в `C:\AI\Engines\llama-server\` с заменой файлов.

После этого `.gguf` модели, `llama-swap` и Open WebUI работают на видеокарте AMD. Повторный запуск установщика сборку Vulkan не перезапишет, если `llama-server.exe` на месте. ComfyUI на AMD под Windows требует отдельной ручной настройки (ROCm через WSL2, ZLUDA или DirectML) и работает медленнее, так что его лучше не ставить. Остальное (Open WebUI, SearXNG, `build-mcp`, голос, облачные API) от видеокарты не зависит.

## Модели

Список проверенных моделей:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\download-model.ps1 -List
```

Скачать модель по короткому имени:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\download-model.ps1 -Model qwen4
```

Скрипт кладёт `.basalt` в `C:\AI\Models\Basalt`, а `.gguf` в `C:\AI\Models\GGUF`, качает через aria2 с докачкой и после загрузки обновляет список моделей. Если ставили не в `C:\AI`, добавьте `-Root "D:\AI"`.

Размеры в таблице такие, как их показывает Windows.

| `-Model` | Модель | Формат | Размер | Видеопамять | Для чего |
|---|---|---|---|---|---|
| `qwen4` | Qwen4-35B-A3B-NVFP4 | `.basalt` | ~32 ГБ | 16 ГБ, RTX 50xx | Основная рекомендуемая. Быстрая MoE, понимает фото и видео |
| `qwen4-uncensored` | Qwen4-35B-A3B-Uncensored-NVFP4 | `.basalt` | ~32 ГБ | 16 ГБ, RTX 50xx | Та же Qwen4 без фильтров отказа |
| `qwen4-abliterated` | Qwen4-35B-A3B-abliterated-NVFP4 | `.basalt` | ~32 ГБ | 16 ГБ, RTX 50xx | Qwen4 с отказами, убранными другим способом |
| `qwen4-gguf` | Qwen4-35B-A3B GGUF Q4_K_M + mmproj | `.gguf` | ~32.8 + 0.8 ГБ | 24+ ГБ или 32+ ГБ ОЗУ | Qwen4 для карт без RTX 50xx, хорошее качество, понимает картинки |
| `qwen4-gguf-compact` | Qwen4-35B-A3B GGUF IQ2_XS + mmproj | `.gguf` | ~22.8 + 0.8 ГБ | 16 ГБ | Сжатая Qwen4 для 16 ГБ без RTX 50xx, понимает картинки |
| `qwen3-8b` | Qwen3-8B Q4_K_M | `.gguf` | ~4.7 ГБ | 8 ГБ | Небольшая модель на каждый день, хорошо знает русский |
| `llama31-8b` | Llama 3.1 8B Instruct Q4_K_M | `.gguf` | ~4.6 ГБ | 8 ГБ | Лёгкий чат, лучше на английском |
| `gemma3-12b` | Gemma 3 12B Instruct Q4_K_M | `.gguf` | ~6.8 ГБ | 12 ГБ | Тексты, пересказы, объяснения |
| `qwen3-14b` | Qwen3-14B Q4_K_M | `.gguf` | ~8.4 ГБ | 12 ГБ | Заметно умнее 8B |
| `qwen3-14b-abliterated` | Qwen3-14B abliterated Q4_K_M | `.gguf` | ~8.4 ГБ | 12 ГБ | Qwen3 14B без фильтров отказа |
| `mistral-small-24b` | Mistral Small 24B Instruct 2501 Q4_K_M | `.gguf` | ~13.3 ГБ | 16 ГБ | Тексты и диалоги |
| `qwen3-30b-a3b` | Qwen3-30B-A3B Instruct 2507 Q4_K_M | `.gguf` | ~17.3 ГБ | 16 ГБ | Быстрая MoE, на 16 ГБ часть может уйти в ОЗУ |
| `qwen3-30b-a3b-q3` | Qwen3-30B-A3B Instruct 2507 Q3_K_M | `.gguf` | ~13.7 ГБ | 16 ГБ | То же, но сильнее сжата |
| `qwen3-coder-30b` | Qwen3-Coder 30B-A3B Instruct Q4_K_M | `.gguf` | ~17.3 ГБ | 16–24 ГБ | Код |
| `qwen3-32b` | Qwen3-32B Q4_K_M | `.gguf` | ~18.4 ГБ | 24 ГБ | Плотная модель, хороша в рассуждениях и текстах, медленнее MoE |
| `qwen25-coder-32b` | Qwen2.5-Coder 32B Instruct Q4_K_M | `.gguf` | ~18.5 ГБ | 24 ГБ | Код |

Что выбрать:

- RTX 50xx с 16 ГБ: `qwen4`, или `qwen4-uncensored`, если не нужны отказы.
- 8 ГБ: `qwen3-8b`. 12 ГБ: `qwen3-14b`.
- 16 ГБ без RTX 50xx, включая AMD: `qwen4-gguf-compact`.
- Нет RTX 50xx, но есть 24+ ГБ видеопамяти или 32+ ГБ ОЗУ: `qwen4-gguf`.
- 24 ГБ и нужен код: `qwen25-coder-32b` или `qwen3-coder-30b`.

`qwen4` и `qwen4-uncensored` отличаются только поведением. Обычная версия иногда отказывается отвечать на спорные просьбы, у версии без цензуры эти ограничения сняты.

Файлы Qwen4 в GGUF весят 24–35 ГБ, потому что внутри лежит большая таблица n-gram эмбеддингов, около 11,5 ГБ. При скачивании `qwen4-gguf` и `qwen4-gguf-compact` скрипт сам кладёт рядом файл зрения `mmproj`, в отдельную подпапку `Models\GGUF\Qwen4-35B-A3B-Q4_K_M\` или `Models\GGUF\Qwen4-35B-A3B-IQ2_XS\`. Для этих моделей нужен llama.cpp b12969 или новее, установщик ставит свежий.

Любую другую модель можно скачать через `-Repo <автор>/<репозиторий> -File <файл>` или просто скопировать в нужную папку и запустить `Refresh-Models.bat`. Модель из нескольких частей и файл `mmproj` кладите в отдельную подпапку вместе с моделью.

## Модули установщика

База ставится всегда. Остальное выбирается в меню или флагом, и любой модуль можно добавить позже повторным запуском.

| Модуль | Что даёт | Место | Порт | Флаг |
|---|---|---|---|---|
| База | Папки, `llama-swap`, Basalt, `llama-server`, Open WebUI, SearXNG, aria2, `Start-AI.bat` / `Stop-AI.bat` / `Refresh-Models.bat` | ~3–5 ГБ без моделей | 3000, 8080, 8085 | нет |
| 1. Build Tools | `build-mcp`: файлы в `C:\AI\Projects`, команды PowerShell, сборка `.exe`, сайты, презентации, Word, Excel, PDF, графики | ~0,3 ГБ | 8086 | `-WithBuildTools` |
| 2. Браузер и медиа | Playwright с Chromium (открыть сайт, скриншот страницы), ffmpeg, yt-dlp, расшифровка аудио и видео. Включает модуль 1 | ~1,5 ГБ | через 8086 | `-WithBrowserMedia` |
| 3. Голос | `voice-server`: распознавание речи (faster-whisper) и русская озвучка (Piper, голоса dmitri и irina). Работает на процессоре | ~1 ГБ | 8087 | `-WithVoice` |
| 4. ComfyUI + Flux.1 Schnell | Генерация картинок | ~20–25 ГБ | 8188 | `-WithComfyUI` |
| 5. КОМПАС-3D | `kompas-mcp`, экспериментальный, выключен по умолчанию | ~0,3 ГБ | 8088 | `-WithKompas` |
| 6. Гибрид: облако + локальная | Pipe для Open WebUI, два режима совместной работы облачной и локальной модели. Выключен по умолчанию | <1 МБ | нет | `-WithHybridPipe` |

Инструменты включаются отдельно в каждом чате: **+** в поле ввода, затем **Инструменты**. Файлы, которые сделала модель, лежат в `C:\AI\Projects`.

Установщик сам пишет `C:\AI\Open-WebUI\docker-compose.yml` с настройками Open WebUI под установленные модули: подключение к `llama-swap`, поиск, инструменты, голос, картинки. На чистой установке остаётся только создать учётную запись. Если Open WebUI уже запускался раньше, часть настроек хранится в его базе и может не обновиться, тогда их надо проверить вручную (см. внизу).

### ComfyUI

ComfyUI рисует картинки по описанию локально, на видеокарте NVIDIA. В сборке используется Flux.1 Schnell в варианте fp8, картинка 1024×1024 готова примерно за 5–8 секунд. По умолчанию модуль выключен: он занимает 20–25 ГБ, нормально работает на NVIDIA с 12–16 ГБ видеопамяти, а на 8 ГБ Flux идёт медленно. Ещё он делит видеопамять с языковой моделью, поэтому иногда большую модель приходится выгружать.

ComfyUI не стартует вместе с `Start-AI.bat`. Когда нужны картинки, запустите `C:\AI\Tools\ComfyUI\Start-ComfyUI.bat`, затем в чате нажмите **+**, включите **Изображение** и опишите картинку. Остановить можно через `Stop-ComfyUI.bat` или `Stop-AI.bat`. На AMD этот модуль лучше пропустить.

### КОМПАС-3D (kompas-mcp), экспериментальный модуль

Модуль даёт модели возможность управлять КОМПАС-3D из чата: создавать документы, чертить, строить 3D-детали, проверять геометрию, экспортировать. Основан на проекте [noki1928/kompas-mcp](https://github.com/noki1928/kompas-mcp) (лицензия MIT).

Модуль экспериментальный. Автор сам предупреждает, что КОМПАС может упасть, поэтому перед работой с важными файлами делайте резервные копии. Выполнение произвольных Python-скриптов в КОМПАС (`KOMPAS_ALLOW_SCRIPTS`) выключено, и файлы запуска его не включают. Автор тестировал сервер на КОМПАС-3D v25, на других версиях совместимость не гарантируется.

Нужен установленный КОМПАС-3D и Python 3.11–3.13. Поставить: `Install.bat -WithKompas`.

Для работы запустите КОМПАС-3D, затем `C:\AI\Tools\kompas-mcp\Start-Kompas-MCP.bat`. Он поднимает мост `mcpo` на порту 8088, Open WebUI ходит к нему по адресу `http://host.docker.internal:8088` с ключом `local`. Остановить: `Stop-Kompas-MCP.bat` или `Stop-AI.bat`. Сам по себе при старте сборки модуль не запускается.

Установщик добавляет коннектор «KOMPAS-3D MCP» в Open WebUI выключенным. У сервера больше 80 инструментов, и их описания съедают контекст, поэтому включайте его только в чатах, где работаете с КОМПАС.

## Облачные модели в Open WebUI

Рядом с локальными моделями можно подключить облачные: OpenAI, xAI, DeepSeek, Gemini, Claude. Добавляется это в **Панель администратора → Настройки → Подключения → OpenAI API → +**, где указываются URL и ваш ключ. Локальное подключение к `http://host.docker.internal:8085/v1` удалять не надо.

Проще всего начать с OpenRouter: один ключ даёт доступ к моделям разных компаний, включая Claude. Запросы к облачным моделям уходят в интернет и обычно платные.

| Сервис | URL | Ключ |
|---|---|---|
| OpenRouter | `https://openrouter.ai/api/v1` | https://openrouter.ai/keys |
| OpenAI | `https://api.openai.com/v1` | https://platform.openai.com/api-keys |
| xAI (Grok) | `https://api.x.ai/v1` | https://console.x.ai |
| DeepSeek | `https://api.deepseek.com/v1` | https://platform.deepseek.com/api_keys |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai/` | https://aistudio.google.com/apikey |
| Anthropic (Claude) | через OpenRouter | https://openrouter.ai/keys |

Подписка ChatGPT Plus или Claude Pro не включает доступ к API, он оплачивается отдельно.

### Гибрид: облако и локальная модель вместе

Модуль 6 (`Install.bat -WithHybridPipe`) добавляет в Open WebUI Pipe «Гибрид: Облако + Локальная». После установки и запуска `Start-AI.bat` он сам появляется в списке моделей двумя пунктами:

- «Гибрид: Облако планирует -> Локальная делает». Облачная модель составляет план, локальная выполняет задачу по этому плану. Облаку уходит только запрос, а основной ответ пишет локальная модель.
- «Гибрид: Локальная делает -> Облако проверяет». Локальная модель пишет черновик, облачная проверяет его и возвращает исправленный вариант.

Облачный ключ вводится в **Панель администратора -> Функции -> «Гибрид: Облако + Локальная» -> Valves** (значок шестерёнки). Там же задаются `CLOUD_API_URL` и `CLOUD_MODEL`, по умолчанию это DeepSeek (`https://api.deepseek.com/v1`, `deepseek-chat`). Подойдёт любой OpenAI-совместимый API из таблицы выше. Локальная модель по умолчанию `Qwen4-35B-A3B-Uncensored-NVFP4`, её имя меняется там же в `LOCAL_MODEL`. Пока ключ не задан, гибрид вместо ответа показывает, куда его вписать.

Если Pipe не появился, создайте учётную запись администратора и запустите `Start-AI.bat` ещё раз. Файл `C:\AI\Tools\hybrid-pipe\hybrid_cloud_local_pipe.py` можно и просто импортировать вручную через Функции.

## Чем это отличается от Ollama, LM Studio и голого llama.cpp

- `llama-server` и Basalt по отдельности запускаются из командной строки, по одной модели за раз. Здесь есть чат в браузере с историей, а модели обоих форматов видны в одном списке и переключаются сами.
- Ollama и LM Studio не запускают модели `.basalt`, а именно они на RTX 50xx дают выигрыш в скорости.
- Поиск в интернете через свой SearXNG работает без ключей и лимитов.
- `build-mcp` позволяет модели прямо из чата делать файлы, документы и собирать `.exe` в `C:\AI\Projects`.
- Всё лежит в одной папке `C:\AI`, скрипты открыты. Минус по сравнению с LM Studio в том, что нужен Docker Desktop.

## Если что-то не работает

- Open WebUI не видит модели. Проверьте, что файл докачался и лежит в `Models\Basalt` или `Models\GGUF`, запустите `Refresh-Models.bat` и посмотрите список на http://localhost:8085/ui/.
- Ошибка 403 с упоминанием host.docker.internal. Запустите `Refresh-Models.bat`: `sync-models.ps1` добавляет Basalt параметр `--allowed-host host.docker.internal`.
- «request exceeds the context window». Начните новый чат. Basalt запускается с `--max-context 262144`, при необходимости это число можно уменьшить в `C:\AI\Router\sync-models.ps1`.
- Модель не пользуется инструментами. Откройте http://localhost:8086/health, должно быть `{"status":"ok"}`. Проверьте, что инструменты включены в этом чате. Маленькие модели справляются хуже, иногда помогает прямо попросить «используй инструменты».
- Модель тормозит. Закройте программы, которые занимают видеокарту, перезапустите сборку через `Stop-AI.bat` и `Start-AI.bat` или возьмите модель поменьше.
- Порт занят. `Stop-AI.bat`, потом `Start-AI.bat`. Если не помогло, перезагрузите компьютер.
- Basalt не понимает картинку или видео. Проверьте, что в `C:\AI\Engines\Basalt\bin\` есть DLL FFmpeg (`avformat-*.dll`, `avcodec-*.dll`, `avutil-*.dll`, `swscale-*.dll`, `swresample-*.dll`, `avfilter-*.dll`, `avdevice-*.dll`). Если их нет, запустите установщик ещё раз.

Сервер инструментов на порту 8086 разрешает модели выполнять команды PowerShell. Не открывайте этот порт в интернет.

## Справочное

<details>
<summary>Структура папки C:\AI</summary>

```
C:\AI
├── Start-AI.bat              запуск всего
├── Stop-AI.bat               остановка всего
├── Refresh-Models.bat        пересобрать список моделей
├── install-modules.json      какие модули установлены (справочно)
├── Docker\                   Docker Desktop, если установлен сюда
├── Docker-Data\              место для дисков Docker при переносе
├── Engines\
│   ├── Basalt\bin\           basalt.exe и DLL FFmpeg 9.1 для зрения
│   └── llama-server\         llama-server.exe и библиотеки CUDA (или Vulkan на AMD)
├── Models\
│   ├── Basalt\               модели .basalt
│   └── GGUF\                 модели .gguf
├── Open-WebUI\
│   ├── docker-compose.yml    контейнеры и настройки Open WebUI
│   └── searxng\settings.yml
├── Router\
│   ├── llama-swap.exe
│   ├── sync-models.ps1       сканер моделей, создаёт config.yaml
│   └── config.yaml           создаётся автоматически, руками не править
├── Tools\
│   ├── aria2\                aria2c.exe
│   ├── build-mcp\            модуль 1, порт 8086
│   ├── media\                ffmpeg, ffprobe, yt-dlp
│   ├── voice-server\         модуль 3, порт 8087
│   ├── ComfyUI\              модуль 4, порт 8188
│   ├── kompas-mcp\           модуль 5, порт 8088
│   └── hybrid-pipe\          модуль 6, Pipe и его регистрация в Open WebUI
└── Projects\                 файлы, которые создаёт модель
```

Перенести диски Docker в `C:\AI\Docker-Data`: закройте Docker Desktop, в **Settings → Resources → Advanced** укажите **Disk image location**. Если такого пункта нет:

```powershell
wsl --shutdown
New-Item -ItemType Directory -Force C:\AI\Docker-Data | Out-Null
wsl --manage docker-desktop --move C:\AI\Docker-Data\main
```

</details>

<details>
<summary>Ручная настройка Open WebUI, если он уже был настроен раньше</summary>

Open WebUI хранит настройки в своей базе, и они важнее переменных окружения. На уже настроенной установке проверьте (аватарка, **Панель администратора**, **Настройки**):

1. **Подключения**: OpenAI API, URL `http://host.docker.internal:8085/v1`, ключ `local`. Ollama API выключить.
2. **Интеграции → Коннекторы** (модуль 1): **+**, OpenAPI, URL `http://host.docker.internal:8086`, спецификация `openapi.json`, вход «Нет».
3. **Аудио** (модуль 3): распознавание и озвучка через движок OpenAI, URL `http://host.docker.internal:8087/v1`, ключ `local`, модели `whisper-1` и `tts-1`, голос `dmitri`.
4. **Изображения** (модуль 4): включить генерацию, тип ComfyUI, URL `http://host.docker.internal:8188`, модель `flux1-schnell-fp8.safetensors`, размер `1024x1024`, шаги `4`. Workflow `C:\AI\Tools\ComfyUI\flux1-schnell-openwebui-workflow.json`, узлы: Prompt 6, Model 4, Width 5, Height 5, Steps 3, Seed 3.
5. **КОМПАС-3D** (модуль 5): в коннекторах **+**, OpenAPI, URL `http://host.docker.internal:8088`, спецификация `openapi.json`, вход Bearer, ключ `local`.

После правки `docker-compose.yml` перезапустите сборку. Предыдущая версия файла сохраняется как `docker-compose.yml.bak`. Старые чаты остаются: том называется `local-ai_open-webui`, как и раньше.

</details>

<details>
<summary>Параметры install.ps1</summary>

| Параметр | Что делает |
|---|---|
| `-Preset Base` / `Recommended` / `Full` | Готовый набор без меню |
| `-WithBuildTools` | Модуль 1 |
| `-WithBrowserMedia` | Модуль 2, включает модуль 1 |
| `-WithVoice` | Модуль 3 |
| `-WithComfyUI` | Модуль 4 |
| `-WithKompas` | Модуль 5, экспериментальный |
| `-WithHybridPipe` | Модуль 6, гибридный Pipe |
| `-WithVisionModel` | Устарел, ничего не делает |
| `-NonInteractive` | Без вопросов, по умолчанию Recommended |
| `-SkipDownloads` | Не скачивать движки базы |
| `-SkipModelDownload` | Не скачивать Flux.1 Schnell |
| `-InstallOfficeLibs:$false` | Не ставить библиотеки для документов и `.exe` |
| `-Root` / `-InstallRoot` | Папка установки, по умолчанию `C:\AI` |

</details>

<details>
<summary>История изменений</summary>

- Исправлены запуск сервера инструментов в `Start-AI.bat`, пути относительно папки установки, том Open WebUI без `external: true`, случайный ключ SearXNG.
- Добавлены модули браузера и медиа, голоса и ComfyUI. Установщик стал модульным и сам пишет `docker-compose.yml`.
- Basalt запускается с `--vision dynamic` и получает библиотеки FFmpeg 9.1. Отдельная vision-модель Qwen3-VL убрана.
- `download-model.ps1` получил каталог моделей: `-List` и `-Model <имя>`. Добавлены GGUF-версии Qwen4.
- `Install.bat` для запуска двойным кликом. Проверка Docker, WSL 2, видеокарты и места, предложение скачать модель в конце установки.
- Экспериментальный модуль КОМПАС-3D (`-WithKompas`, порт 8088).
- Модуль 6, гибридный Pipe «облако + локальная модель» (`-WithHybridPipe`). Регистрируется в Open WebUI при запуске `Start-AI.bat`.

</details>

## Лицензия

MIT, см. [LICENSE](LICENSE). Движки, Docker и модели распространяются под своими лицензиями.
