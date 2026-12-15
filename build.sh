#!/usr/bin/env bash
set -o errexit

pip install -r requirements.txt
# --clear: сначала удаляем старую копию staticfiles, иначе Django пропускает файлы, которые считает «не изменившимися»,
# и на сервере остаётся старый CSS/JS
python manage.py collectstatic --noinput --clear
python manage.py migrate --noinput
