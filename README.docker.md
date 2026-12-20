# Music Tagger (self-hosted web, Docker / Portainer)

Веб-версия запускается на сервере в Docker и управляется из браузера (ПК/телефон в одной сети).

- По умолчанию **авторизация выключена** (удобно для локальной LAN).
- Опционально можно включить простой пароль (`APP_PASSWORD`).
- **Не публикуйте сервис в интернет без пароля/HTTPS.**

## Что делает сервис

- Сканирует папку с музыкой (`MP3/FLAC/M4A`)
- Ищет метаданные (Deezer, Apple Music, MusicBrainz, Spotify, Яндекс Музыка)
- Даёт вручную проверить/исправить результат
- Записывает теги и обложки в файлы
- Делает резервную копию перед записью и умеет откатывать изменения

---

## Вариант A (рекомендуется): деплой через Portainer Stack из Git

Это самый удобный вариант: Portainer сам соберёт образ из репозитория.

### 1) Подготовьте папки на сервере

SSH на сервер и выполните:

```bash
sudo mkdir -p /home/media/dockercompose/mp3tagger/config
sudo chown -R 1000:1000 /home/media/dockercompose/mp3tagger/config   # подставьте ваш UID/GID (см. ниже)
ls -ld /mnt/mediadrive/music_sorted
```

Проверьте, какой UID/GID должен иметь доступ к музыке:

```bash
id
# или для конкретного пользователя:
id youruser
```

Если музыка принадлежит, например, `1000:1000`, используйте эти значения в `PUID/PGID`.

> Важно: контейнеру нужны права **на чтение и запись** в `/mnt/mediadrive/music_sorted`, иначе теги не запишутся.

### 2) Создайте Stack в Portainer

Portainer -> **Stacks** -> **Add stack**:

- **Name:** `mp3tagger`
- **Build method:** Git repository (или "Repository")
- **Repository URL:** URL вашего git-репозитория с этим проектом
- **Compose path:** `docker-compose.yml` (если файл в корне репо)

> Важно: в `docker-compose.yml` не должно быть строки `image:` (только `build: .`). Иначе Portainer попытается скачать образ из реестра и получит ошибку `pull access denied`.

В Environment variables (или прямо в compose) задайте при необходимости:

- `PUID` / `PGID` — UID/GID владельца музыки
- `TZ` — таймзона
- `APP_PASSWORD` — (опционально) пароль на вход

Нажмите **Deploy the stack**.

### 3) Откройте веб-интерфейс

- `http://<IP_СЕРВЕРА>:8075`

Например: `http://192.168.1.10:8075`

---

## Вариант B: Portainer Stack (Web editor) без Git

Если репозиторий не подключаете, можно вставить compose вручную, но тогда Portainer должен иметь доступ к Dockerfile/контексту сборки. Проще всего использовать Вариант A.

Если образ уже собран и загружен в реестр, используйте такой стек:

```yaml
services:
  mp3tagger:
    image: your-registry/mp3tagger-web:latest
    container_name: mp3tagger
    ports:
      - "8075:8080"
    volumes:
      - /home/media/dockercompose/mp3tagger/config:/config
      - /mnt/mediadrive/music_sorted:/music
    environment:
      - TZ=Europe/Kyiv
      - MUSIC_ROOT=/music
      - CONFIG_DIR=/config
      - PUID=1000
      - PGID=1000
      - UMASK=022
      # - APP_PASSWORD=change-me
      # - APP_AUTH_SECRET=long-random-secret
    restart: unless-stopped
```

---

## Вариант C: Docker Compose на сервере (без Portainer UI)

```bash
mkdir -p /home/media/dockercompose
cd /home/media/dockercompose
git clone <URL_ВАШЕГО_РЕПО> mp3tagger
cd mp3tagger

# отредактируйте docker-compose.yml при необходимости (PUID/PGID/порт)
docker compose up -d --build
```

Проверка:

```bash
docker compose ps
docker compose logs -f mp3tagger
```

---

## Настройка под ваш сервер (ваш путь)

У вас музыка лежит в:

```text
/mnt/mediadrive/music_sorted
```

В `docker-compose.yml` уже прописан маппинг:

```yaml
volumes:
  - /home/media/dockercompose/mp3tagger/config:/config
  - /mnt/mediadrive/music_sorted:/music
```

Это значит:
- на сервере вы работаете с реальной папкой `/mnt/mediadrive/music_sorted`
- внутри контейнера она видна как `/music`
- в веб-интерфейсе выбираете папки внутри `/music` (это и есть ваша `music_sorted`)

## Права доступа (важно)

`PUID/PGID` управляют тем, от имени какого пользователя контейнер пишет в `/config` и в библиотеку.

Узнать UID/GID:

```bash
ls -ln /mnt/mediadrive/music_sorted | head
id <пользователь>
```

Пример: если видите `1000 1000`, поставьте:

```yaml
- PUID=1000
- PGID=1000
```

Если библиотека только для чтения (RO) — приложение сможет сканировать/искать, но **не сможет записывать теги**.

## Опциональный пароль (выключен по умолчанию)

Если захотите защитить вход (например, в общей LAN), раскомментируйте:

```yaml
- APP_PASSWORD=ваш_пароль
- APP_AUTH_SECRET=длинная_случайная_строка
```

`APP_AUTH_SECRET` нужен, чтобы cookie-сессия не инвалидировалась при перезапуске контейнера (можно не задавать, но тогда после перезапуска может потребоваться повторный вход).

## Как пользоваться

1. Откройте web UI.
2. В поле папки укажите подпапку внутри `/music` (или нажмите **Обзор…**) и нажмите **Сканировать**.
3. Выберите источники и поля -> **Начать поиск**.
4. На шаге **Подтверждение** проверьте совпадения, поправьте поля/выберите вариант/используйте ручной поиск.
5. Нажмите **Записать в файлы** (создастся резервная копия).
6. При необходимости откройте **Резервные копии** и восстановите теги.

## Настройки источников

- **Deezer / Apple / MusicBrainz** — работают без ключей.
- **Spotify** — нужны `Client ID` и `Client Secret` (задаются в UI -> ⚙ Настройки).
- **Яндекс Музыка** — токен опционален (только если источник отвечает ошибками).
- Если Яндекс недоступен в вашей стране, в `⚙ Настройки` заполните **Прокси для Яндесу**
  (`http://user:pass@host:port` или `socks5://host:1080`). Он используется только для
  Яндекс API и обложек с `yandex.net`; остальные источники идут через общее поле **Прокси**.
  Пустое поле = использовать общий прокси.
  Можно вставлять строку из списка прокси как есть: `92.51.13.112 8080 HTTP`,
  `46.191.182.87 1080 SOCKS5` — тип и «прозрачный/анонимный» определятся автоматически.
  Для приватных прокси с паролем: `http://user:pass@ip:port` / `socks5://user:pass@ip:port`
  (спецсимволы в пароле нужно кодировать: `@` → `%40`).

Настройки сохраняются в `/home/media/dockercompose/mp3tagger/config/settings.json`.

## Обновление

### Если стек из Git (Portainer)
- Stacks -> `mp3tagger` -> **Pull and redeploy** (или Rebuild)

### Если через compose на сервере
```bash
cd /home/media/dockercompose/mp3tagger
git pull
docker compose up -d --build
```

## Резервное копирование

- Резервные копии тегов/обложек лежат в `/home/media/dockercompose/mp3tagger/config/backups/`.
- Перед записью копия создаётся автоматически.
- Восстановление доступно из UI (полностью или для конкретной копии).

## Типовые проблемы

### "Permission denied" при записи
- Неверные `PUID/PGID`
- Том `/music` смонтирован read-only
- На хосте нет прав на запись в `/mnt/mediadrive/music_sorted`

Проверьте:

```bash
docker exec -it mp3tagger sh -lc 'id; touch /music/.write_test && rm -f /music/.write_test && echo OK'
```

### Не видно папку музыки
- Проверьте volume: `/mnt/mediadrive/music_sorted:/music`
- Убедитесь, что папка существует на сервере и примонтирована

### Порт занят (например, 8095)
В compose поменяйте маппинг, например:

```yaml
ports:
  - "8075:8080"
```

Тогда UI будет на `http://<IP_СЕРВЕРА>:8075`.

## Безопасность

- Для локальной сети можно без пароля.
- Если открываете доступ шире LAN (VPN/прокси/интернет) — включите `APP_PASSWORD` и ставьте за HTTPS reverse proxy.
