"""build.py - turns content/ (Markdown) into a complete static website in site/docs/ (what GitHub Pages serves).

    python build.py            build everything into docs/
    python build.py --serve    build, then open a local preview at http://localhost:8765/

Layout
    config.json            site name, tagline, email, categories, nav, ad/affiliate IDs
    content/posts/*.md     one file per article (YAML front matter between --- lines, then Markdown)
    content/pages/*.md     about, contact, privacy policy, affiliate disclosure
    content/images/        photos + generated graphics (copied to docs/images/)
    templates/*.html       Jinja2 templates
    assets/                css + favicon (copied to docs/assets/)

Front matter is written either by hand or by Pages CMS (the admin screen), so it is parsed as real YAML:
quoted strings, true/false, and dates all work. A post with  draft: true  is skipped.

Markdown extras
    > **SmartSelect Tip:** ...          renders as a highlighted tip box
    ::product Name | /images/x.jpg | Best for: ... | amazon=URL | selkirk=URL | target=URL
                                        renders an affiliate product card (links get rel="sponsored")
    plus the fenced review blocks documented in COMPONENTS.md (quick / picks / compare / specs / buyif / verdict / faq / cta)
"""
import os, re, sys, json, shutil, datetime, html, http.server, socketserver
import markdown
import yaml
import components  # review/affiliate blocks (see COMPONENTS.md)
from jinja2 import Environment, FileSystemLoader, select_autoescape

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, ".."))
CONTENT = os.path.join(ROOT, "content")
OUT = os.path.join(HERE, "docs")
CFG = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))

env = Environment(loader=FileSystemLoader(os.path.join(HERE, "templates")), autoescape=select_autoescape(["html"]))
DECO_VARIANT = {}   # page address -> which version of the wallpaper it wears (filled in build(); see config page_background_variants)
env.globals.update(deco_variant=lambda url: DECO_VARIANT.get(str(url), 'wall'), deco_n=lambda url: 1 + (sum(ord(ch) for ch in str(url)) % 4), site=CFG, now=datetime.datetime.now(), asset_v=datetime.datetime.now().strftime('%Y%m%d%H%M'))

MD = markdown.Markdown(extensions=["extra", "toc", "smarty", "sane_lists", "attr_list"], extension_configs={"toc": {"toc_depth": "2-3"}})


# ----------------------------------------------------------------------------------------------------------
def slugify(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")


def truthy(v):
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("true", "yes", "1", "on")


def as_date(v):
    if isinstance(v, datetime.datetime):
        return v.date()
    if isinstance(v, datetime.date):
        return v
    s = str(v or "").strip()
    try:
        return datetime.date.fromisoformat(s[:10])
    except ValueError:
        return datetime.date.today()


def parse_front_matter(text):
    """YAML front matter (what Pages CMS writes) with a forgiving fallback for hand-typed  key: value  lines."""
    meta, body = {}, text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end > 0:
            raw = text[3:end]
            try:
                meta = yaml.safe_load(raw) or {}
                if not isinstance(meta, dict):
                    raise ValueError("front matter is not a mapping")
            except Exception:
                meta = {}
                for line in raw.strip("\n").split("\n"):
                    if ":" in line:
                        k, v = line.split(":", 1)
                        meta[k.strip()] = v.strip().strip('"').strip("'")
            body = text[end + 4:]
    meta = {k: ("" if v is None else v) for k, v in meta.items()}
    return meta, body.lstrip("\n")


def product_card(m):
    parts = [p.strip() for p in m.group(1).split("|")]
    name = parts[0]; image = ""; best = ""; links = []
    for p in parts[1:]:
        if p.startswith("/") or p.startswith("http"):
            image = p
        elif "=" in p and p.split("=", 1)[0] in ("amazon", "selkirk", "target", "link"):
            store, url = p.split("=", 1)
            label = {"amazon": "Check price on Amazon", "selkirk": "See it at Selkirk", "target": "See it at Target", "link": "See it"}[store]
            links.append((store, url, label))
        else:
            best = p
    btns = "".join('<a class="btn btn-%s" href="%s" rel="sponsored nofollow noopener" target="_blank">%s</a>' % (s, html.escape(u, True), l) for s, u, l in links)
    img = '<img src="%s" alt="%s" loading="lazy" width="320" height="320">' % (html.escape(image, True), html.escape(name, True)) if image else ""
    return ('<div class="product-card%s">%s<div class="product-body"><h4>%s</h4>%s</div><div class="product-actions">%s</div>'
            '<p class="product-note">We may earn a commission if you buy through this link. It never changes what you pay.</p></div>'
            % ("" if image else " no-image", img, html.escape(name), ("<p>%s</p>" % html.escape(best)) if best else "", btns))


def product_group(m):
    """consecutive ::product lines (blank lines allowed between them) become one side-by-side row of cards"""
    cards = [product_card(re.match(r"::product (.+)", line.strip())) for line in m.group(0).split("\n") if line.strip().startswith("::product ")]
    return '\n<div class="product-grid cols-%d">%s</div>\n' % (min(len(cards), 3), "".join(cards))


def label_table_cells(m):
    """each body cell gets data-label="<its column heading>", so a phone can show a table as stacked cards"""
    table = m.group(0)
    head = re.search(r"<thead>(.*?)</thead>", table, flags=re.S)
    if not head:
        return table
    names = [html.escape(html.unescape(re.sub(r"<[^>]+>", "", h)).strip(), True) for h in re.findall(r"<th[^>]*>(.*?)</th>", head.group(1), flags=re.S)]

    def row(rm):
        i = [-1]

        def cell(cm):
            i[0] += 1
            name = names[i[0]] if i[0] < len(names) else ""
            return "<%s%s data-label=\"%s\">" % (cm.group(1), cm.group(2), name)
        return "<tr>" + re.sub(r"<(td|th)([^>]*)>", cell, rm.group(1)) + "</tr>"

    body = re.search(r"<tbody>(.*?)</tbody>", table, flags=re.S)
    if not body:
        return table
    return table.replace(body.group(1), re.sub(r"<tr>(.*?)</tr>", row, body.group(1), flags=re.S))


def picture_figure(m):
    """a picture on its own line (+ the caption under it) -> <figure class="pic pic-SIZE">, so size, text-wrap and caption travel together"""
    img, cap = m.group(1), m.group(2)
    size = (re.search(r'class="[^"]*img-([a-z]+)', img) or [None, "full"])[1]
    if "loading=" not in img:
        img = img.replace("<img", '<img loading="lazy"', 1)
    src = re.search(r'src="(/[^"]+)"', img)
    w, h = image_size(os.path.join(CONTENT, src.group(1).lstrip("/"))) if src else (None, None)
    wide = " is-wide" if (w and h and w >= h * 1.25) else ""     # a wide picture set to Large fills the column
    return '<figure class="pic pic-%s%s">%s%s</figure>' % (size, wide, img, ("<figcaption>%s</figcaption>" % cap) if cap else "")


def render_markdown(body):
    body = re.sub(r"(?:^::product .+$\n?)(?:\n*^::product .+$\n?)*", product_group, body, flags=re.M)
    MD.reset()
    out = MD.convert(body)
    out = components.render(out)
    out = re.sub(r'<table class="ss-(?:compare|table)">.*?</table>', label_table_cells, out, flags=re.S)
    out = re.sub(r'<p>(<img[^>]*>)</p>(?:\s*<p class="caption">(.*?)</p>)?', picture_figure, out, flags=re.S)
    # tip boxes: blockquotes whose first bold text ends with "Tip:" or similar
    out = re.sub(r'<blockquote>\s*<p><strong>([^<]*?(Tip|Checklist|Note)[^<]*?)</strong>', r'<blockquote class="tip"><p><strong>\1</strong>', out)
    # external links open in a new tab
    out = re.sub(r'<a href="(https?://[^"]+)"', r'<a href="\1" target="_blank" rel="noopener"', out)
    return out, MD.toc_tokens


def image_size(path):
    try:
        from PIL import Image
        with Image.open(path) as im:
            return im.size
    except Exception:
        return (None, None)


def reading_time(html_text):
    words = len(re.sub(r"<[^>]+>", " ", html_text).split())
    return max(1, round(words / 220)), words


def auto_summary(html_text, limit=155):
    """first real paragraph, as plain text, cut at a word boundary (used when a post has no Short summary)"""
    for m in re.finditer(r"<p>(.*?)</p>", html_text, flags=re.S):
        t = html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
        if len(t) > 40 and "(Replace this paragraph.)" not in t:
            return t if len(t) <= limit else t[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "..."
    return ""


def display_date(d):
    return d.strftime("%B %d, %Y").replace(" 0", " ")


# ----------------------------------------------------------------------------------------------------------
def pacific_today():
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo("America/Los_Angeles")).date()
    except Exception:
        return (datetime.datetime.utcnow() - datetime.timedelta(hours=8)).date()


TODAY = pacific_today()
SCHEDULED = []


def load_posts():
    posts = []
    del SCHEDULED[:]
    pdir = os.path.join(CONTENT, "posts")
    files = []  # posts live in content/posts and in one level of sub-folders (one per posting template: guides, reviews, checklists, stories, imported)
    for root, dirs, names in os.walk(pdir):
        for fn in names:
            if fn.endswith(".md") and not fn.startswith("_"):
                files.append(os.path.join(root, fn))
    for path in sorted(files):
        fn = os.path.basename(path)
        meta, body = parse_front_matter(open(path, encoding="utf-8").read())
        if truthy(meta.get("draft", False)):
            continue
        if not str(meta.get("title", "")).strip():
            print("skipping %s: no title" % fn); continue
        html_body, toc = render_markdown(body)
        minutes, words = reading_time(html_body)
        slug = slugify(meta.get("slug") or fn[:-3])
        cat = str(meta.get("category") or "Beginner Guides")
        catcfg = CFG["categories"].get(cat, {"slug": slugify(cat), "blurb": ""})
        img = str(meta.get("image") or "")
        auto_img = not img       # Mom may skip the main picture: then no big photo on top, and cards use her first picture (or the court photo)
        if auto_img:
            first = re.search(r'<img[^>]+src="(/[^"]+)"', html_body)
            img = (first.group(1) if first else "") or CFG.get("default_post_image", "")
        w, h = image_size(os.path.join(CONTENT, img.lstrip("/"))) if img else (None, None)
        date = as_date(meta.get("date"))
        if date > TODAY:          # scheduled: goes live on its date (the site rebuilds itself every morning)
            SCHEDULED.append(dict(title=str(meta["title"]), slug=slug, date=date.isoformat(), date_display=display_date(date)))
            continue
        posts.append(dict(
            meta=meta, slug=slug, url="/%s/" % slug, title=str(meta["title"]), seo_title=str(meta.get("seo_title") or meta["title"]),
            description=str(meta.get("description") or "") or auto_summary(html_body), date=date, date_display=display_date(date),
            category=cat, category_slug=catcfg["slug"], category_url="/category/%s/" % catcfg["slug"],
            image=img, image_auto=auto_img, image_alt=str(meta.get("image_alt") or meta["title"]), image_w=w, image_h=h, image_focus=str(meta.get("image_focus") or ""),
            body=html_body, toc=toc, minutes=minutes, words=words, affiliate=truthy(meta.get("affiliate", False)),
            author=str(meta.get("author") or CFG["author"]), updated=(as_date(meta["updated"]).isoformat() if meta.get("updated") else ""),
            updated_display=(display_date(as_date(meta["updated"])) if meta.get("updated") else "")))
    for p in posts:
        credit = str(p["meta"].get("image_credit") or "").strip()
        p["image_credit_html"] = re.sub(r"^<p>|</p>$", "", markdown.markdown(credit).strip()) if credit else ""
    posts.sort(key=lambda p: (p["date"], p["slug"]), reverse=True)
    return posts


def load_pages():
    pages = []
    pdir = os.path.join(CONTENT, "pages")
    for fn in sorted(os.listdir(pdir)):
        if not fn.endswith(".md"):
            continue
        meta, body = parse_front_matter(open(os.path.join(pdir, fn), encoding="utf-8").read())
        if truthy(meta.get("draft", False)):
            continue
        html_body, _ = render_markdown(body)
        slug = slugify(meta.get("slug") or fn[:-3])
        pages.append(dict(meta=meta, slug=slug, url="/%s/" % slug, title=str(meta.get("title") or slug), description=str(meta.get("description") or ""),
                          body=html_body, template=str(meta.get("template") or "page.html")))
    return pages


def write(path, text):
    full = os.path.join(OUT, path.lstrip("/"))
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def copytree(src, dst):
    if os.path.isdir(src):
        shutil.copytree(src, dst, dirs_exist_ok=True)


# ----------------------------------------------------------------------------------------------------------
def build():
    # clear docs/ but keep a .git if one is there (older deploy model); the GitHub Action builds into a clean checkout
    os.makedirs(OUT, exist_ok=True)
    for name in os.listdir(OUT):
        if name == ".git":
            continue
        p = os.path.join(OUT, name)
        shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
    copytree(os.path.join(CONTENT, "images"), os.path.join(OUT, "images"))
    copytree(os.path.join(HERE, "assets"), os.path.join(OUT, "assets"))

    posts = load_posts(); pages = load_pages()
    cats = []
    for name, c in CFG["categories"].items():
        cats.append(dict(name=name, slug=c["slug"], url="/category/%s/" % c["slug"], blurb=c["blurb"], kicker=c.get("kicker", ""), label=c.get("label", ""), posts=[p for p in posts if p["category"] == name]))
    ctx = dict(posts=posts, pages=pages, cats=cats)
    # softer versions of the wallpaper by section (Mom 12/7, Lewis 12/10). Home + journal keep the full wall.
    dv = CFG.get("page_background_variants") or {}
    DECO_VARIANT.clear()
    for c in cats:
        if dv.get(c["slug"]): DECO_VARIANT[c["url"]] = dv[c["slug"]]
    for p in posts:
        if dv.get(p["category_slug"]): DECO_VARIANT[p["url"]] = dv[p["category_slug"]]
    for pg in pages:
        if dv.get("pages"): DECO_VARIANT[pg["url"]] = dv["pages"]

    featured = posts[0] if posts else None   # the newest post leads the home page (Lewis 10/21: the blog is the main thing)
    write("index.html", env.get_template("home.html").render(featured=featured, latest=posts[:7], page_url="/", **ctx))
    for p in posts:
        related = [q for q in posts if q["slug"] != p["slug"] and q["category"] == p["category"]][:3] or [q for q in posts if q["slug"] != p["slug"]][:3]
        write(p["url"] + "index.html", env.get_template("post.html").render(post=p, related=related, page_url=p["url"], **ctx))
    write("/blog/index.html", env.get_template("journal.html").render(page_url="/blog/", **ctx))
    write("/admin/index.html", env.get_template("admin.html").render(page_url="/admin/", **ctx))   # Mom's sign-in page
    write("/admin/hub/index.html", env.get_template("hub.html").render(page_url="/admin/hub/", **ctx))   # "My blog": visits, schedule, ads checklist
    for c in cats:
        write(c["url"] + "index.html", env.get_template("category.html").render(cat=c, page_url=c["url"], **ctx))
    for pg in pages:
        write(pg["url"] + "index.html", env.get_template(pg["template"]).render(page=pg, page_url=pg["url"], **ctx))
    write("404.html", env.get_template("404.html").render(page_url="/404.html", **ctx))
    # forwarding pages for old addresses (Mom's first Hostinger site): /privacy, /gear, /blog/<old-slug> ...
    for src, dst in CFG.get("redirects", {}).items():
        target = CFG["url"].rstrip("/") + dst
        write(src.rstrip("/") + "/index.html",
              '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Moved</title><link rel="canonical" href="%s">'
              '<meta name="robots" content="noindex"><meta http-equiv="refresh" content="0; url=%s"></head>'
              '<body><p>This page moved to <a href="%s">%s</a>.</p></body></html>' % (target, dst, dst, target))

    # machine files
    base = CFG["url"].rstrip("/")
    # sitemap: each page carries the date it really last changed (Google ignores a sitemap where every date is "today")
    def last_change(p):
        return p["updated"] or p["date"].isoformat()
    newest = max([last_change(p) for p in posts] or [TODAY.isoformat()])
    entries = [("/", newest), ("/blog/", newest)] + [(p["url"], last_change(p)) for p in posts]
    entries += [(c["url"], max([last_change(p) for p in c["posts"]] or [newest])) for c in cats]
    for pg in pages:
        entries.append((pg["url"], str(pg["meta"].get("updated") or newest)[:10]))
    write("sitemap.xml", '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' +
          "".join("  <url><loc>%s%s</loc><lastmod>%s</lastmod></url>\n" % (base, u, d) for u, d in entries) + "</urlset>\n")
    # numbers for the "My blog" page in the writing desk (what is live, what is scheduled, which posts carry Judy's own photos)
    own = lambda p: "/photos/judy/" in p["image"] or "/photos/judy/" in p["body"]
    write("hub-data.json", json.dumps({
        "built": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "today": TODAY.isoformat(),
        "posts": [{"title": p["title"], "url": p["url"], "date": p["date"].isoformat(), "updated": p["updated"], "image": p["image"], "own_photo": own(p), "words": p["words"]} for p in posts],
        "scheduled": sorted(SCHEDULED, key=lambda s: s["date"]),
        "about_photo": bool(CFG.get("author_photo")), "contact_form": bool(CFG.get("contact_form")),
    }, ensure_ascii=False))
    write("robots.txt", "User-agent: *\nAllow: /\n\nSitemap: %s/sitemap.xml\n" % base)
    if CFG.get("adsense_client"):
        write("ads.txt", "google.com, %s, DIRECT, f08c47fec0942fa0\n" % CFG["adsense_client"].replace("ca-", ""))
    items = "".join("  <item><title>%s</title><link>%s%s</link><guid>%s%s</guid><pubDate>%s</pubDate><description>%s</description></item>\n"
                    % (html.escape(p["title"]), base, p["url"], base, p["url"], p["date"].strftime("%a, %d %b %Y 08:00:00 GMT"), html.escape(p["description"])) for p in posts)
    write("feed.xml", '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel><title>%s</title><link>%s/</link><description>%s</description>\n%s</channel></rss>\n'
          % (html.escape(CFG["site_name"]), base, html.escape(CFG["description"]), items))
    # photo library for the writing desk: every picture under content/images/photos (+ credits from credits.json)
    photos_dir = os.path.join(CONTENT, "images", "photos")
    credits = {}
    cpath = os.path.join(photos_dir, "credits.json")
    if os.path.exists(cpath):
        credits = json.load(open(cpath, encoding="utf-8"))
    library = []
    for root, dirs, names in os.walk(photos_dir):
        for fn in sorted(names):
            if fn.lower().endswith((".jpg", ".jpeg", ".png", ".webp")) and not fn.startswith(("logo", "LOGO", "cropped")):
                rel = os.path.relpath(os.path.join(root, fn), CONTENT).replace("\\", "/")
                info = credits.get(rel.split("images/photos/", 1)[-1], {})
                w, h = image_size(os.path.join(root, fn))
                library.append({"url": "/" + rel, "title": info.get("title") or fn.rsplit(".", 1)[0].replace("-", " ").replace("_", " "), "credit": info.get("credit", ""), "alt": info.get("alt", ""), "width": w, "height": h})
    write("photos.json", json.dumps(library, ensure_ascii=False))
    host = CFG["url"].split("//", 1)[1].strip("/")
    write("CNAME", host + "\n")
    write(".nojekyll", "")
    write("site.webmanifest", json.dumps({"name": CFG["site_name"], "short_name": "SmartSelect", "icons": [{"src": "/assets/icon-512.png", "sizes": "512x512", "type": "image/png"}],
                                          "theme_color": "#0b0f2a", "background_color": "#ffffff", "display": "browser", "start_url": "/"}, indent=1))
    print("built %d posts, %d pages, %d categories -> %s" % (len(posts), len(pages), len(cats), OUT))
    return posts


def serve():
    os.chdir(OUT)

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

    with socketserver.TCPServer(("127.0.0.1", 8765), Handler) as httpd:
        print("preview at http://127.0.0.1:8765/  (Ctrl+C to stop)")
        httpd.serve_forever()


if __name__ == "__main__":
    build()
    if "--serve" in sys.argv:
        serve()
