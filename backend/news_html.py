"""Static public news lists. Never execute scripts or fetch referenced assets."""
import re
from urllib.parse import urljoin,urlsplit,parse_qs
from lxml import html

GK="www.gamekee.com"
GB="news.gamebase.com.tw"
GNN="gnn.gamer.com.tw"
GM="www.gematsu.com"
PATHS={GK:"/news",GB:"/news/newslist",GNN:"/",GM:"/platforms/mobile"}


def identify(text):
    m=re.search(r"saved from url=\(\d+\)(https://[^\s<>]+)",text[:2048],re.I)
    if not m:raise ValueError("请选择 Chrome 保存的资讯列表 HTML")
    u=urlsplit(m[1].replace("&amp;","&"))
    host=u.netloc
    if host not in PATHS or not u.path.startswith(PATHS[host]):
        raise ValueError("无法识别资讯来源")
    q=parse_qs(u.query)
    if (host==GB and q.get("type")!=["mobile"]) or (host==GNN and q.get("k")!=["4"]):
        raise ValueError("请保存手游专栏页面")
    return host


def label(el):
    return " ".join(s.strip() for s in el.itertext() if s.strip())


def cls(name):
    return "contains(concat(' ',normalize-space(@class),' '),' "+name+" ')"


def parse(host,text):
    if not text.strip():return []
    doc=html.fromstring(text,parser=html.HTMLParser(no_network=True))
    if host==GM:
        links=doc.xpath('//main//article//h2//a[@href] | //main//article//h3//a[@href]')
    elif host==GK:
        links=doc.xpath('//a['+cls("item")+' or '+cls("news-item")+']')
    elif host==GB:
        links=doc.xpath('//a[contains(@href,"/news/detail/")]')
    else:
        links=doc.xpath('//*['+cls("GN-lbox2D")+' or '+cls("GN-lbox2F")+']//a[contains(@href,"detail.php")]')
    out={}
    for a in links:
        u=urlsplit(urljoin("https://"+host+"/",a.get("href","")))
        if u.netloc!=host or u.scheme!="https":continue
        if host==GNN:
            sn=parse_qs(u.query).get("sn",[""])[0]
            if not sn.isdigit():continue
            url="https://"+host+"/detail.php?sn="+sn
        else:
            if host==GM and not re.match(r"^/20\d\d/\d{1,2}/",u.path):continue
            if host==GK and not u.path.endswith(".html") and "news-item" not in a.get("class",""):continue
            if host==GB and "intro" in a.get("class","").split():continue
            url="https://"+host+u.path
        if url in out:continue
        titles=a.xpath('.//*['+cls("title")+'] | .//h2 | .//h3')
        title=label(titles[0] if titles else a)
        if len(title)<6:continue
        if host==GNN:desc=a.xpath('../following-sibling::p[1]')
        elif host==GM:desc=a.xpath('ancestor::article[1]//*['+cls("strapline")+']')
        elif host==GB:desc=a.xpath('../*['+cls("intro")+']')
        else:desc=a.xpath('.//*['+cls("desc")+'] | .//p')
        out[url]=(url,title[:300],label(desc[0])[:500] if desc else "",True)
    return list(out.values())
