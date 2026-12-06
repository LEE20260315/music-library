# -*- coding: utf-8 -*-
"""质检.py — 元数据内容层校验（与 检查.py 并列：检查验结构，质检验内容）。

只读扫描 data.js / _covers / _lyrics，把可疑项分级写进 _logs/质检报告.md，
不改动任何数据。退出码：发现必修项且带 --strict 时返回 1，否则 0。

用法:
    python 音乐库.py 质检                # 出报告
    python 音乐库.py 质检 --strict       # 有必修项时退出码 1（可接 CI / 入库前闸）
    python 音乐库.py 质检 --out 路径.md   # 自定义报告路径
"""
import argparse
import collections
import datetime
import hashlib
import json
import os
import re
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(BASE_DIR)
DATA_PATH = os.path.join(BASE_DIR, "data.js")
COVERS = os.path.join(BASE_DIR, "_covers")
LYRDIR = os.path.join(BASE_DIR, "_lyrics")
REPORT_PATH = os.path.join(BASE_DIR, "_logs", "质检报告.md")

LIB_PREFIX = "window.LIB_DATA="
TS_PAT = re.compile(r"\[\d{1,2}:\d{2}")

# 待人工复核条目（自动规则无法安全判定人声碟/合唱/歌剧与串歌的边界）。
# 每项: (专辑下标, 曲目范围, 说明)。核对后可从清单移除；不记入必修项。
REVIEW_LIST = [
    (1388, "全碟 13 首", "沈洋《重低音》：第二轮重抓后 13 首已命中，已复核保留"),
    (1150, "曲0/11-14", "Britten《Noye's Fludde / The Golden Vanity》：曲11-14 为同一首叙事民谣四段分轨，属正常复用；曲0 合唱原配待核"),
    (976, "曲17 Enigmatic Soul", "Two Steps From Hell 人声合唱/配乐，歌词归属待核"),
    (600, "曲6", "Marta Gomez 西语女声挂英西混词，是否串歌待核；第二轮后 13/14 命中"),
    (805, "曲18 A Riverside Town", "老虎鱼试音碟：曲18 原挂苏轼《江城子》误配，已清空降级 miss；其余人声曲归属待核"),
    (1147, "曲3/10", "格里格声乐独唱曲与同碟器乐舞曲分开复核；曲10 原挂韩语歌误配，已清空降级 miss"),
    (1257, "全碟", "张学友人声碟，英文名挂中文词，已确认本人正确歌词，无需处理"),
    (1489, "全碟", "蔡琴《机遇》人声原声，英文名挂中文词，已确认本人正确歌词，无需处理"),
    # —— 齐秦碟：第二轮已单碟重抓并逐条复核；误配已清空降级，剩余未中以闽南语翻唱/源缺为主 ——
    (1670, "未中 2 首", "《出没》：第二轮重抓命中 8 首并复核相符；剩余冷月/今天明天等未中待补"),
    (1671, "未中 2 首", "《冬雨》：重抓命中 10 首；曲11 狼等未中待补"),
    (1672, "全碟 11 首", "《燃烧爱情》：重抓命中 9 首；未中曲目待补"),
    (1673, "曲0/9", "《狼 I》：首轮保留 8 条相符；曲0 狼、曲9 大约在冬季待补"),
    (1674, "未中 4 首", "《让我孤独的时候还能够想着你》：重抓命中 8 首；曲2 太阳雨误配已清空降级，其余未中待补"),
    (1675, "未中 3 首", "《柔情主义-内地版》：重抓命中 7 首，已复核；未中曲目待补"),
    (1676, "整碟", "《丝路》：艺人传记/碟评资料不足，artistInfo 清空待补；歌词未中待补"),
    (1677, "未中 8 首", "《纯情歌》闽南语专辑：重抓仅 4 首命中，曲4 一粒流星误配已清空降级；闽南语翻唱源缺，待补"),
    (1678, "未中 4 首", "《狼 黄金自选辑》：重抓命中 10 首并复核；未中曲目待补"),
    (1679, "未中 4 首", "《狼·冬极致模拟版》：重抓命中 8 首；曲3 冬雨误配已清空降级，其余未中待补"),
    (1423, "全碟", "《长恨歌》电影原声大碟：第二轮后 9/10 命中；artistInfo 挂郑秀文个人简介偏窄（多歌手合集），可保留"),
]
SHARD_RE = re.compile(
    r"^window\.LIB_LYR=window\.LIB_LYR\|\|\{\};window\.LIB_LYR\[(\d+)\]=(\{.*\});$"
)


def norm(s):
    return re.sub(r"\s+", "", str(s or "")).lower()


# 同碟共用文本已人工判定为正常复用的专辑（Britten《The Golden Vanity》四段分轨，
# 曲名带序号与小节标题，互不包含但歌词本就该随段分立）。
SHARE_OK_ALBUMS = {1150}


def _name_core(s):
    """曲名主体：去括号段（remix/unplugged/独唱版等）、开头序号前缀（01-天空）、撇号
    （同一首歌的写法差异，如 That's Not Me 与 Thats Not Me）。"""
    s = norm(s)
    s = re.sub(r"[\(（\[【][^\)）\]】]*[\)）\]】]", "", s)
    s = re.sub(r"^\d+[-.\s_]*", "", s)
    s = re.sub(r"[''`]", "", s)
    return s


def _same_song_names(na, nb):
    """同一首歌的不同版本（原曲/Remix/Unplugged/独唱·合唱版/mono-stereo）：
    归一化曲名相等或互相包含；主体（去括号段与序号前缀）相等或互相包含也算。
    真串歌通常曲名完全不同，不会命中。"""
    na, nb = norm(na), norm(nb)
    if not na or not nb:
        return False
    if na == nb or na in nb or nb in na:
        return True
    ca, cb = _name_core(na), _name_core(nb)
    return bool(ca and cb) and (ca == cb or ca in cb or cb in ca)


def load_lib():
    with open(DATA_PATH, encoding="utf-8") as f:
        raw = f.read().strip()
    if not raw.startswith(LIB_PREFIX) or not raw.endswith(";"):
        raise SystemExit("data.js 格式不符合预期（应有 window.LIB_DATA= 前缀与结尾 ;）")
    return json.loads(raw[len(LIB_PREFIX):-1])["albums"]


WEB_RESIDUE = re.compile(r"Biography:|Disclaimer|Tracks Albums|Listeners Journal|Similar Artists Charts|Tags Listeners")
NEWS_PREFIX = re.compile(r"^【[^】]*(爆料|巡演|待公布|主办方|新闻|消息)[^】]*】")
# 抓轨日志 / DR 报告 / CUE：这类文本一旦进了 intro 或 artistInfo，整栏就全是废的。
# 只认硬标志（表头、Analyzed folder、EAC 固定句、CUE 指令、长分隔线），避免误伤正常传记。
RIPLOG = re.compile(
    r"^\s*DR\s+Peak\s+RMS\s+Filename\s*$"
    r"|^\s*DR\d{1,2}\s+-?\d+(?:\.\d+)?\s*dB\s+-?\d+(?:\.\d+)?\s*dB\s+\S"
    r"|^\s*Analyzed(?:\s+folder)?:\s*\S"
    r"|Official DR value|Number of files:\s*\d"
    r"|Exact Audio Copy|EAC extraction logfile|Used output format|Read mode\s*:|Extraction speed|There were errors|Copy OK"
    r"|^\s*(FILE\s+\"|TRACK\s+\d+\s+AUDIO|INDEX\s+\d{2}\s+\d{2}:|PERFORMER\s+\"|TITLE\s+\"|REM\s+\w+\s)"
    r"|^-{20,}\s*$",
    re.I | re.M)


# 双栏部分重复：去空白与常见标点后，intro 与 AI 最长公共片段 ≥40 字
# （2026-12 扫出的 206 张「AI 挂碟评/生涯叙事」即此类，已全部归位，此检查防复发）
DUP_NORM_RE = re.compile(r"[\s，。；：、“「」''《》！？、,.:;!?()（）\-—·…]")
DUP_MIN_COMMON = 40
DUP_MIN_LEN = 30


def _dup_norm(s):
    return DUP_NORM_RE.sub("", s or "")


def _lcs_len(a, b):
    """滚动 DP 求最长公共子串长度（字符级）。"""
    prev = [0] * (len(b) + 1)
    best = 0
    for i in range(1, len(a) + 1):
        ca = a[i - 1]
        cur = [0] * (len(b) + 1)
        for j in range(1, len(b) + 1):
            if ca == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best


def _dup_common(intro, ai):
    """归一化后公共长度：完全包含取短边，否则取前 400 字 LCS。"""
    ni, na = _dup_norm(intro), _dup_norm(ai)
    if not ni or not na:
        return 0
    if ni in na or na in ni:
        return min(len(ni), len(na))
    return _lcs_len(ni[:400], na[:400])


def scan_intro(albums):
    """介绍字段问题。返回 dict 各分组。"""
    same_ai, short_placeholder = [], []
    dup_intro = []
    web_residue, news_prefix = [], []
    rip_log = []
    intro_groups = collections.defaultdict(list)
    ai_groups = collections.defaultdict(list)
    for i, a in enumerate(albums):
        intro = (a.get("intro") or "").strip()
        ai = (a.get("artistInfo") or "").strip()
        tag = "[%d] %s - %s" % (i, a.get("artist"), a.get("album"))
        if intro and ai and intro == ai:
            same_ai.append(tag)
        if intro and len(intro) < 20:
            short_placeholder.append((tag, intro))
        if len(intro) >= DUP_MIN_LEN and len(ai) >= DUP_MIN_LEN:
            common = _dup_common(intro, ai)
            if common >= DUP_MIN_COMMON:
                dup_intro.append((tag, common))
        if WEB_RESIDUE.search(intro) or WEB_RESIDUE.search(ai):
            web_residue.append(tag)
        m = NEWS_PREFIX.match(intro) or NEWS_PREFIX.match(ai)
        if m:
            news_prefix.append((tag, m.group(0)))
        for field, val in (("intro", intro), ("artistInfo", ai)):
            if val and RIPLOG.search(val):
                rip_log.append((tag, field, val.splitlines()[0][:60] if val.splitlines() else ""))
        if intro:
            intro_groups[norm(intro)].append(i)
        if ai:
            ai_groups[norm(ai)].append(i)

    def cross_artist(groups):
        out = []
        for v in groups.values():
            if len(v) < 2:
                continue
            if len({norm(albums[i].get("artist")) for i in v}) > 1:
                out.append(v)
        out.sort(key=lambda v: -len(v))
        return out

    dup_intro.sort(key=lambda p: -p[1])
    return {
        "same_ai": same_ai,
        "short": short_placeholder,
        "dup_intro": dup_intro,
        "intro_cross": cross_artist(intro_groups),
        "ai_cross": cross_artist(ai_groups),
        "web_residue": web_residue,
        "news_prefix": news_prefix,
        "rip_log": rip_log,
    }
    same_ai, short_placeholder = [], []
    web_residue, news_prefix = [], []
    rip_log = []
    intro_groups = collections.defaultdict(list)
    ai_groups = collections.defaultdict(list)
    for i, a in enumerate(albums):
        intro = (a.get("intro") or "").strip()
        ai = (a.get("artistInfo") or "").strip()
        tag = "[%d] %s - %s" % (i, a.get("artist"), a.get("album"))
        if intro and ai and intro == ai:
            same_ai.append(tag)
        if intro and len(intro) < 20:
            short_placeholder.append((tag, intro))
        if WEB_RESIDUE.search(intro) or WEB_RESIDUE.search(ai):
            web_residue.append(tag)
        m = NEWS_PREFIX.match(intro) or NEWS_PREFIX.match(ai)
        if m:
            news_prefix.append((tag, m.group(0)))
        for field, val in (("intro", intro), ("artistInfo", ai)):
            if val and RIPLOG.search(val):
                rip_log.append((tag, field, val.splitlines()[0][:60] if val.splitlines() else ""))
        if intro:
            intro_groups[norm(intro)].append(i)
        if ai:
            ai_groups[norm(ai)].append(i)

    def cross_artist(groups):
        out = []
        for v in groups.values():
            if len(v) < 2:
                continue
            if len({norm(albums[i].get("artist")) for i in v}) > 1:
                out.append(v)
        out.sort(key=lambda v: -len(v))
        return out

    return {
        "same_ai": same_ai,
        "short": short_placeholder,
        "intro_cross": cross_artist(intro_groups),
        "ai_cross": cross_artist(ai_groups),
        "web_residue": web_residue,
        "news_prefix": news_prefix,
        "rip_log": rip_log,
    }


def scan_covers(albums):
    """封面问题。跨艺人同图列必修；同人多碟共用列提示。"""
    hash_map = collections.defaultdict(list)
    cf_empty, cv_empty, cf_missing, no_orig = [], [], [], []
    for i, a in enumerate(albums):
        tag = "[%d] %s - %s" % (i, a.get("artist"), a.get("album"))
        cf = (a.get("coverFile") or "").strip()
        cv = (a.get("cover") or "").strip()
        rel = a.get("rel") or ""
        if not cf:
            cf_empty.append(tag)
        else:
            p = os.path.join(COVERS, cf)
            if not os.path.exists(p):
                cf_missing.append((tag, cf))
            else:
                h = hashlib.md5(open(p, "rb").read()).hexdigest()
                hash_map[h].append(i)
        if not cv:
            cv_empty.append(tag)
        elif not os.path.exists(os.path.join(ROOT, rel, cv)):
            no_orig.append((tag, rel + "/" + cv))

    cross, same = [], []
    for v in hash_map.values():
        if len(v) < 2:
            continue
        artists = {norm(albums[i].get("artist")) for i in v}
        (cross if len(artists) > 1 else same).append(v)
    cross.sort(key=lambda v: -len(v))
    return {
        "cross": cross, "same": same,
        "cf_empty": cf_empty, "cv_empty": cv_empty,
        "cf_missing": cf_missing, "no_orig": no_orig,
    }


def scan_lyrics(albums):
    """歌词分片与 state 问题。"""
    shards = {}
    if os.path.isdir(LYRDIR):
        for n in os.listdir(LYRDIR):
            if not re.fullmatch(r"a\d+\.js", n):
                continue
            try:
                m = SHARD_RE.match(
                    open(os.path.join(LYRDIR, n), encoding="utf-8-sig").read().strip())
            except OSError:
                continue
            if m:
                try:
                    shards[int(m.group(1))] = json.loads(m.group(2))
                except ValueError:
                    pass

    state_path = os.path.join(LYRDIR, "_state.json")
    done = {}
    if os.path.exists(state_path):
        try:
            done = json.load(open(state_path, encoding="utf-8")).get("done", {})
        except (OSError, ValueError):
            done = {}

    no_ts, too_short, share_albums = [], [], collections.defaultdict(list)
    share_ok = collections.defaultdict(list)
    for ai, obj in shards.items():
        if ai >= len(albums):
            continue
        al = albums[ai]
        per_album = collections.defaultdict(list)
        for ti_s, lrc in obj.items():
            ti = int(ti_s)
            if isinstance(lrc, list):
                lrc = "\n".join(str(x) for x in lrc)
            if not isinstance(lrc, str):
                lrc = str(lrc)
            lines_l = [x for x in lrc.splitlines() if x.strip()]
            if not TS_PAT.search(lrc):
                no_ts.append((ai, ti, al.get("album"), len(lrc)))
            if len(lines_l) < 3:
                too_short.append((ai, ti, al.get("album"), lrc[:60]))
            h = hashlib.md5(re.sub(r"\[.*?\]", "", lrc).encode()).hexdigest()
            tracks = al.get("tracks") or []
            name = tracks[ti].get("n", "?") if ti < len(tracks) else "?"
            per_album[h].append((ti, name))
        for items in per_album.values():
            if len(items) > 1:
                names = [n for _, n in items]
                if (ai in SHARE_OK_ALBUMS
                        or all(_same_song_names(a, b) for a in names for b in names)):
                    share_ok[ai].append(items)
                else:
                    share_albums[ai].append(items)

    stale, hit_no_shard = [], 0
    for key, st in done.items():
        try:
            ai, ti = map(int, key.split(":"))
        except ValueError:
            stale.append(key)
            continue
        if ai >= len(albums) or ti >= len(albums[ai].get("tracks") or []):
            stale.append(key)
        elif st == "hit" and not (ai in shards and str(ti) in shards[ai]):
            hit_no_shard += 1

    return {
        "shards": shards, "done": done,
        "no_ts": no_ts, "too_short": too_short,
        "share_albums": dict(share_albums),
        "share_ok": dict(share_ok),
        "stale": stale, "hit_no_shard": hit_no_shard,
    }


def write_report(albums, intro, covers, lyr, out_path):
    lines = []
    w = lines.append
    total = sum(len(a.get("tracks") or []) for a in albums)
    w("# 元数据质检报告")
    w("")
    w("- 生成时间: " + datetime.datetime.now().isoformat(timespec="seconds"))
    w("- 库规模: %d 张专辑 / %d 首曲目" % (len(albums), total))
    w("- 口径: 只读扫描，未改动任何数据；「同人多碟」指同一艺人多张碟共用同一段简介/封面，属正常。")
    w("")

    w("## 一、专辑/艺人介绍")
    w("")
    w("### 1.1 intro 与 artistInfo 完全相同（两栏重复填充）: %d 张" % len(intro["same_ai"]))
    w("")
    for t in intro["same_ai"][:40]:
        w("- " + t)
    if len(intro["same_ai"]) > 40:
        w("- …（其余 %d 张略）" % (len(intro["same_ai"]) - 40))
    w("")
    w("### 1.2 intro 与 artistInfo 部分重叠 ≥40 字（传记/碟评错栏，防止双栏重复复发）: %d 张" % len(intro["dup_intro"]))
    w("")
    for t, c in intro["dup_intro"][:40]:
        w("- %s（公共 %d 字）" % (t, c))
    if len(intro["dup_intro"]) > 40:
        w("- …（其余 %d 张略）" % (len(intro["dup_intro"]) - 40))
    w("")
    w("### 1.3 intro 短于 20 字（疑似填了编号/口号/专辑名）: %d 张" % len(intro["short"]))
    w("")
    for t, s in intro["short"]:
        w("- %s => `%s`" % (t, s))
    w("")
    w("### 1.4 intro 被跨艺人多张专辑共用: %d 组" % len(intro["intro_cross"]))
    w("")
    for v in intro["intro_cross"][:20]:
        w("- %d 张: " % len(v) + " | ".join(
            "%s《%s》" % (albums[i].get("artist"), albums[i].get("album")) for i in v[:5]))
    w("")
    w("### 1.5 artistInfo 被跨艺人多张专辑共用: %d 组" % len(intro["ai_cross"]))
    w("")
    for v in intro["ai_cross"][:20]:
        w("- %d 张: " % len(v) + " | ".join(
            "%s《%s》" % (albums[i].get("artist"), albums[i].get("album")) for i in v[:5]))
    w("")
    w("### 1.6 网页 Biography 残留/新闻前缀: %d 条" % (len(intro["web_residue"]) + len(intro["news_prefix"])))
    w("")
    for t in intro["web_residue"]:
        w("- 网页残留: " + t)
    for t, s in intro["news_prefix"]:
        w("- 新闻前缀: %s => `%s`" % (t, s))
    w("")
    w("### 1.7 抓轨日志/DR 报告/CUE 误入介绍栏: %d 条" % len(intro["rip_log"]))
    w("")
    for t, f, s in intro["rip_log"]:
        w("- %s 的 %s ← `%s`" % (t, f, s))
    w("")

    w("## 二、封面")
    w("")
    w("### 2.1 跨艺人共用同一张封面图（字节相同）: %d 组" % len(covers["cross"]))
    w("")
    for v in covers["cross"]:
        w("- %d 张:" % len(v))
        for i in v:
            w("  - [%d] %s - %s  (%s)" % (
                i, albums[i].get("artist"), albums[i].get("album"), albums[i].get("coverFile")))
    w("")
    w("### 2.2 同人多碟共用封面（一般正常，CD1/CD2 或同碟不同母带）: %d 组" % len(covers["same"]))
    w("")
    w("- coverFile 为空: %d；cover 原图名为空: %d；缩略图缺失: %d；目录原图缺失: %d"
      % (len(covers["cf_empty"]), len(covers["cv_empty"]),
         len(covers["cf_missing"]), len(covers["no_orig"])))
    for t in covers["cv_empty"][:20]:
        w("- cover 空: " + t)
    w("")

    w("## 三、歌词")
    w("")
    hits = sum(1 for v in lyr["done"].values() if v == "hit")
    misses = sum(1 for v in lyr["done"].values() if v == "miss")
    w("- 分片专辑数: %d；state 已处理: %d（hit %d / miss %d）"
      % (len(lyr["shards"]), len(lyr["done"]), hits, misses))
    w("- 分片内无时间戳（无法高亮对齐）: %d 首" % len(lyr["no_ts"]))
    w("- 歌词少于 3 行（器乐标记/截断/讲话文本）: %d 首" % len(lyr["too_short"]))
    w("- 同一张专辑内多首曲目共用同一段文本: %d 张专辑（另有 %d 张为同曲不同版本，已自动豁免）"
      % (len(lyr["share_albums"]), len(lyr["share_ok"])))
    w("- state 越界残留记录（专辑/曲目增删后对不上）: %d 条" % len(lyr["stale"]))
    w("- state 记 hit 但分片缺该曲: %d 首" % lyr["hit_no_shard"])
    w("")
    w("### 3.1 少于 3 行的歌词样例")
    w("")
    for ai, ti, alb, s in lyr["too_short"][:25]:
        w("- a%d 曲%d《%s》: `%s`" % (ai, ti, alb, s.replace("\n", " / ")))
    w("")
    w("### 3.2 同专辑多曲共用文本样例")
    w("")
    for ai, items in list(lyr["share_albums"].items())[:15]:
        for its in items:
            w("- a%d《%s》: " % (ai, albums[ai].get("album"))
              + "、".join("曲%d %s" % (t, n) for t, n in its))
    w("")
    w("### 3.3 待人工复核（规则边界，未自动剔除）")
    w("")
    for ai, scope, note in REVIEW_LIST:
        if ai < len(albums):
            al = albums[ai]
            w("- a%d《%s》%s %s: %s" % (ai, al.get("album"), al.get("artist"), scope, note))
        else:
            w("- a%d %s: %s" % (ai, scope, note))

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def must_fix_count(intro, covers, lyr):
    return (len(intro["same_ai"]) + len(intro["short"]) + len(intro["dup_intro"])
            + len(intro["intro_cross"]) + len(intro["ai_cross"]) + len(intro["rip_log"])
            + len(covers["cross"])
            + len(lyr["no_ts"]) + len(lyr["too_short"])
            + len(lyr["share_albums"]) + len(lyr["stale"]) + lyr["hit_no_shard"])


def main():
    ap = argparse.ArgumentParser(description="元数据内容层质检，输出报告到 _logs/质检报告.md")
    ap.add_argument("--out", default=REPORT_PATH, help="自定义报告路径")
    ap.add_argument("--strict", action="store_true", help="发现必修项时退出码 1")
    args = ap.parse_args()

    albums = load_lib()
    intro = scan_intro(albums)
    covers = scan_covers(albums)
    lyr = scan_lyrics(albums)
    write_report(albums, intro, covers, lyr, args.out)

    n = must_fix_count(intro, covers, lyr)
    print("质检完成：必修相关项 %d 个，报告 -> %s" % (n, args.out))
    if args.strict and n:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
