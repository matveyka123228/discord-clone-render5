#!/usr/bin/env python3
"""
Патч «аватары в сообщениях».

Запуск: положите файл в корень проекта (рядом с manage.py) и выполните
    python apply_avatar_patch.py

Что делает (и пропускает то, что уже сделано, поэтому запускать можно повторно):
  1. chat/views.py     — безопасная avatar_url(), поле "avatar" в JSON личных сообщений и сообщений каналов.
  2. static/js/chat.js — новое сообщение в канале рисуется с картинкой, а не только буквой.
  3. static/js/dm.js   — то же для личных сообщений.
  4. templates/chat/main.html — аватар в сообщениях при загрузке страницы; новая версия chat.js (против кеша).
  5. templates/chat/dm.html   — новая версия dm.js.
  6. build.sh          — collectstatic с --clear (иначе Render может отдать старые файлы).
  7. staticfiles/      — если папка есть, туда копируются обновлённые chat.js, dm.js и avatar-fix.css.
  8. static/css/avatar-fix.css и templates/base.html — файл со стилями аватара и его подключение (если их нет).
  9. Размеры картинки аватара вписываются прямо в элемент (в JS и в шаблонах), чтобы аватар не раздувался,
     даже если CSS не загрузился или закеширован.
Старые версии файлов сохраняются в папке _avatar_patch_backup.
"""
import os
import re
import shutil
import sys

ROOT = os.getcwd()
BACKUP = os.path.join(ROOT, "_avatar_patch_backup")
changed = []
skipped = []
problems = []
modified = set()   # какие файлы реально изменил этот запуск

SAFE_AVATAR_URL = '''def avatar_url(user):
    """Ссылка на аватар или пустая строка. Аватар никогда не должен ломать отправку сообщений."""
    try:
        profile = user.friend_profile
        return profile.avatar.url if profile.avatar else ""
    except Exception:
        return ""
'''

IMG_STYLE = "width:100%;height:100%;object-fit:cover;border-radius:50%;display:block"

JS_AVATAR_NEW = '''{i}const avatar = document.createElement("div");
{i}avatar.className = "avatar";
{i}if (m.avatar) {{                       // у автора есть аватар: показываем картинку
{i}  const img = document.createElement("img");
{i}  img.src = m.avatar;
{i}  img.alt = "";
{i}  img.style.cssText = "width:100%;height:100%;object-fit:cover;border-radius:50%;display:block";
{i}  avatar.style.overflow = "hidden";
{i}  avatar.append(img);
{i}}} else {{                              // нет аватара: первая буква имени
{i}  avatar.textContent = m.author.charAt(0).toUpperCase();
{i}}}
'''

JS_AVATAR_OLD = re.compile(
    r'([ \t]*)const avatar = document\.createElement\("div"\);\n'
    r'[ \t]*avatar\.className = "avatar";\n'
    r'[ \t]*avatar\.textContent = m\.author\.charAt\(0\)\.toUpperCase\(\);\n'
)

HTML_AVATAR_OLD = '<div class="avatar">{{ m.author.username|slice:":1"|upper }}</div>'
HTML_AVATAR_NEW = ('<div class="avatar">{% if m.author.friend_profile.avatar %}'
                   '<img src="{{ m.author.friend_profile.avatar.url }}" alt="">'
                   '{% else %}{{ m.author.username|slice:":1"|upper }}{% endif %}</div>')


def read(path):
    with open(path, "rb") as f:
        text = f.read().decode("utf-8")
    crlf = "\r\n" in text
    return text.replace("\r\n", "\n"), crlf


def write(path, text, crlf):
    if crlf:
        text = text.replace("\n", "\r\n")
    with open(path, "wb") as f:
        f.write(text.encode("utf-8"))


def backup(rel):
    dst = os.path.join(BACKUP, rel)
    if not os.path.exists(dst):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(ROOT, rel), dst)


def patch(rel, fn):
    path = os.path.join(ROOT, rel)
    if not os.path.exists(path):
        problems.append(f"{rel}: файл не найден (запускаете из корня проекта?)")
        return
    text, crlf = read(path)
    try:
        new, notes = fn(text, rel)
    except Exception as exc:  # на всякий случай: ничего не ломаем
        problems.append(f"{rel}: не удалось применить ({exc})")
        return
    for n in notes:
        (problems if n.startswith("!") else skipped if n.startswith("=") else changed).append(f"{rel}: {n.lstrip('!=')}")
    if new != text:
        if rel.endswith(".py"):
            try:
                compile(new, rel, "exec")
            except SyntaxError as exc:
                problems.append(f"{rel}: после правки получилась ошибка синтаксиса ({exc}); файл НЕ изменён")
                return
        backup(rel)
        write(path, new, crlf)
        modified.add(rel)


def block(text, header_regex):
    """Тело верхнеуровневой функции: от 'def ...' до следующей строки без отступа."""
    m = re.search(header_regex + r'\n(?:(?:[ \t]+.*)?\n)*', text, re.M)
    return m


def add_after_line(text, blk, marker, new_line):
    """Вставляет new_line после строки с marker внутри блока blk. Возвращает новый текст или None."""
    body = blk.group(0)
    lm = re.search(r'^([ \t]*)' + re.escape(marker) + r'.*\n', body, re.M)
    if not lm:
        return None
    body2 = body[:lm.end()] + lm.group(1) + new_line + "\n" + body[lm.end():]
    return text[:blk.start()] + body2 + text[blk.end():]


def fix_views(text, rel):
    notes = []
    # 1) avatar_url
    m = block(text, r'^def avatar_url\([^)]*\):')
    if m:
        if "except Exception" in m.group(0):
            notes.append("=avatar_url уже безопасная")
        else:
            text = text[:m.start()] + SAFE_AVATAR_URL + "\n\n" + text[m.end():]
            notes.append("avatar_url заменена на безопасную версию")
    else:
        text = text.rstrip("\n") + "\n\n\n" + SAFE_AVATAR_URL
        notes.append("добавлена функция avatar_url")
    # 2) личные сообщения
    m = block(text, r'^def dm_json\([^)]*\):')
    if not m:
        notes.append("!не нашёл функцию dm_json — личные сообщения пропущены")
    elif '"avatar"' in m.group(0):
        notes.append("=dm_json уже отдаёт аватар")
    else:
        new = add_after_line(text, m, '"author": m.sender.username,', '"avatar": avatar_url(m.sender),')
        if new is None:
            notes.append('!в dm_json нет строки "author": m.sender.username, — добавьте "avatar": avatar_url(m.sender), вручную')
        else:
            text = new
            notes.append('в dm_json добавлено поле "avatar"')
    # 3) сообщения каналов
    m = block(text, r'^def messages_api\([^)]*\):')
    if not m:
        notes.append("!не нашёл функцию messages_api — каналы пропущены")
    elif '"avatar"' in m.group(0):
        notes.append("=messages_api уже отдаёт аватар")
    else:
        new = add_after_line(text, m, '"author": m.author.username,', '"avatar": avatar_url(m.author),')
        if new is None:
            notes.append('!в messages_api нет строки "author": m.author.username, — добавьте "avatar": avatar_url(m.author), вручную')
        else:
            text = new
            notes.append('в messages_api добавлено поле "avatar"')
    # 4) запросы без лишних обращений к базе
    if 'select_related("author")' in text:
        text = text.replace('select_related("author")', 'select_related("author__friend_profile")')
        notes.append("запросы сообщений каналов подгружают профили автора")
    if '.select_related("sender", "receiver")' in text:
        text = text.replace('.select_related("sender", "receiver")', '.select_related("sender__friend_profile", "receiver")')
        notes.append("запрос личных сообщений подгружает профили")
    return text, notes


def fix_js(text, rel):
    if "if (m.avatar)" in text:
        if "img.style.cssText" in text:
            return text, ["=уже рисует аватар-картинку"]
        m = re.search(r'([ \t]*)img\.alt = "";\n', text)
        if not m:
            return text, ["!не нашёл img.alt = \"\"; — добавьте img.style.cssText вручную"]
        ind = m.group(1)
        add = (ind + 'img.style.cssText = "' + IMG_STYLE + '";\n'
               + ind + 'avatar.style.overflow = "hidden";\n')
        return text[:m.end()] + add + text[m.end():], ["в картинку аватара добавлены встроенные размеры"]
    m = JS_AVATAR_OLD.search(text)
    if not m:
        return text, ["!не нашёл три строки создания аватара (const avatar … textContent) — замените вручную"]
    new = text[:m.start()] + JS_AVATAR_NEW.format(i=m.group(1)) + text[m.end():]
    return new, ["сообщение теперь рисуется с картинкой аватара"]


def bump(text, js_name):
    pat = re.compile(r"(\{% static ['\"]js/" + re.escape(js_name) + r"['\"] %\})(\?v=(\d+))?")
    m = pat.search(text)
    if not m:
        return text, None
    ver = int(m.group(3)) + 1 if m.group(3) else 2
    return text[:m.start()] + m.group(1) + f"?v={ver}" + text[m.end():], ver


def fix_main_html(text, rel):
    notes = []
    if HTML_AVATAR_OLD in text:
        text = text.replace(HTML_AVATAR_OLD, HTML_AVATAR_NEW)
        notes.append("аватар в сообщениях при загрузке страницы")
    elif "m.author.friend_profile.avatar" in text:
        notes.append("=аватар в сообщениях уже есть")
    else:
        notes.append("!не нашёл строку с аватаром сообщения в main.html — замените вручную")
    text, n = inline_img_styles(text)
    if n:
        notes.append(f"встроенные размеры у картинок аватара: {n}")
    if "static/js/chat.js" in modified:      # версия растёт только если сам файл поменялся
        text, ver = bump(text, "chat.js")
        notes.append(f"chat.js подключается как ?v={ver}" if ver else "!не нашёл подключение chat.js")
    return text, notes


IMG_TAG = re.compile(r'<img src="(\{\{ [^}]*?avatar\.url \}\})" alt="">')


def inline_img_styles(text):
    new, n = IMG_TAG.subn(lambda m: '<img src="' + m.group(1) + '" alt="" style="' + IMG_STYLE + '">', text)
    return new, n


def fix_dm_html(text, rel):
    notes = []
    text, n = inline_img_styles(text)
    if n:
        notes.append(f"встроенные размеры у картинок аватара: {n}")
    if "static/js/dm.js" in modified:
        text, ver = bump(text, "dm.js")
        notes.append(f"dm.js подключается как ?v={ver}" if ver else "!не нашёл подключение dm.js")
    return text, notes


AVATAR_CSS = """/* Аватары-картинки: вписываем в круг (сообщения, шапка, список друзей, участники и т. д.).
   Подключается в base.html после style.css. */
.avatar,
.avatar.small,
.avatar.tiny { overflow: hidden; }

.avatar img {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;      /* картинка заполняет круг без искажений */
  border-radius: 50%;
}
"""


def ensure_css():
    rel = "static/css/avatar-fix.css"
    path = os.path.join(ROOT, rel)
    if os.path.exists(path):
        skipped.append(rel + ": файл уже есть")
    elif not os.path.isdir(os.path.join(ROOT, "static", "css")):
        problems.append("static/css не найдена — файл avatar-fix.css не создан")
        return
    else:
        with open(path, "wb") as f:
            f.write(AVATAR_CSS.encode("utf-8"))
        changed.append(rel + ": создан")
        modified.add(rel)
    dst_dir = os.path.join(ROOT, "staticfiles", "css")
    if os.path.isdir(dst_dir):
        dst = os.path.join(dst_dir, "avatar-fix.css")
        if not os.path.exists(dst) or open(dst, "rb").read() != open(path, "rb").read():
            shutil.copyfile(path, dst)
            changed.append("staticfiles/css/avatar-fix.css: копия обновлена")


def fix_base_html(text, rel):
    if "avatar-fix.css" in text:
        return text, ["=avatar-fix.css уже подключён"]
    m = re.search(r'^([ \t]*)<link[^>]*css/style\.css[^>]*>[ \t]*\n', text, re.M)
    if not m:
        return text, ["!не нашёл подключение style.css в base.html — добавьте вручную: "
                      '<link rel="stylesheet" href="{% static \'css/avatar-fix.css\' %}?v=1">']
    link = m.group(1) + '<link rel="stylesheet" href="{% static "css/avatar-fix.css" %}?v=1">\n'
    return text[:m.end()] + link + text[m.end():], ["avatar-fix.css подключён после style.css"]


def fix_build(text, rel):
    if "collectstatic" not in text:
        return text, ["!в build.sh нет collectstatic"]
    if "--clear" in text:
        return text, ["=collectstatic уже с --clear"]
    return re.sub(r"(collectstatic[^\n]*?)(\s*\n)", lambda m: m.group(1) + " --clear" + m.group(2), text, count=1), ["collectstatic теперь с --clear"]


def mirror(rel):
    src = os.path.join(ROOT, "static", "js", rel)
    dst = os.path.join(ROOT, "staticfiles", "js", rel)
    if os.path.exists(src) and os.path.isdir(os.path.dirname(dst)):
        same = os.path.exists(dst) and open(src, "rb").read() == open(dst, "rb").read()
        if not same:
            shutil.copyfile(src, dst)
            changed.append(f"staticfiles/js/{rel}: копия обновлена")


def main():
    if not os.path.exists(os.path.join(ROOT, "manage.py")):
        print("Положите этот файл в корень проекта (рядом с manage.py) и запустите оттуда.")
        sys.exit(1)
    patch("chat/views.py", fix_views)
    patch("static/js/chat.js", fix_js)
    patch("static/js/dm.js", fix_js)
    patch("templates/chat/main.html", fix_main_html)
    patch("templates/chat/dm.html", fix_dm_html)
    patch("build.sh", fix_build)
    ensure_css()
    patch("templates/base.html", fix_base_html)
    mirror("chat.js")
    mirror("dm.js")

    print("\n=== Сделано ===")
    print("\n".join("  + " + c for c in changed) or "  (ничего нового)")
    if skipped:
        print("\n=== Уже было, пропущено ===")
        print("\n".join("  = " + s for s in skipped))
    if problems:
        print("\n=== ТРЕБУЕТ ВНИМАНИЯ ===")
        print("\n".join("  ! " + p for p in problems))
    print("\nДальше: проверьте сайт локально, затем закоммитьте и запушьте изменения.")


if __name__ == "__main__":
    main()
