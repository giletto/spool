"""Build the static demo using the same dashboard as the loopback server."""

from shutil import copyfile

from runtime import DEMO, ROOT, SITE, build_runtime


def build() -> None:
    build_runtime(
        [
            "spool/__init__.py",
            "spool/demo.py",
            "spool/experiment.py",
            "spool/store.py",
            "spool/replay.py",
        ]
    )
    static = ROOT / "spool" / "static"
    for name in ("app.js", "styles.css", "plex.woff2", "OFL.txt"):
        copyfile(static / name, SITE / name)
    for name in ("sandbox.css", "sandbox.js"):
        copyfile(DEMO / name, SITE / name)
    html = (static / "index.html").read_text(encoding="utf-8")
    template = (DEMO / "sandbox.html").read_text(encoding="utf-8")
    head, controls = template.split("<!-- controls -->")
    html = html.replace('<html lang="en">', '<html lang="en" data-sandbox>')
    html = html.replace("</head>", head + "</head>").replace("<main>", controls + "<main>")
    html = html.replace(">Connecting</span>", ">Starting…</span>")
    html = html.replace('id="connect">Capture guide', 'id="connect" disabled>New event')
    (SITE / "index.html").write_text(html, encoding="utf-8")


if __name__ == "__main__":
    build()
