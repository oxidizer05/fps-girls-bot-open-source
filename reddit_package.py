"""Self-contained manual Reddit handoff. No network, model or publishing calls."""
import base64
import html
from pathlib import Path
from string import Template

from markdown_it import MarkdownIt

import reddit_post


def build(did, prepared, source, image=None):
    prepared = reddit_post.validate(prepared)
    body = reddit_post.body_markdown(prepared, source)
    # Model text is untrusted: raw HTML and remote images never become active.
    renderer = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"]).disable("image")
    preview = renderer.render(body)
    picture = "<p>EN-обложка пока не готова. Проверь её перед публикацией.</p>"
    if image:
        ext, mime = ("png", "image/png") if image.startswith(b"\x89PNG\r\n\x1a\n") else ("jpg", "image/jpeg")
        data = "data:" + mime + ";base64," + base64.b64encode(image).decode("ascii")
        picture = (f'<img src="{data}" alt="English cover">'
                   f'<a class="button" href="{data}" download="fpsgirls_reddit_{int(did)}_en.{ext}">'
                   'Скачать картинку</a>')
    template = Template(Path(__file__).with_name("reddit_package.html").read_text(encoding="utf-8"))
    return template.substitute(number=int(did), title=html.escape(prepared["title"]),
        markdown=html.escape(body), preview=preview, picture=picture,
        submit=html.escape(reddit_post.SUBMIT_URL, quote=True)).encode("utf-8")
