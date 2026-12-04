"""Step 6: select stock footage before rendering.
Normally Groq judges preview images. The explicitly requested one-video trial may skip that judge,
but it keeps strict Pixabay subject-tag requirements and never substitutes a neighbouring scene.
If no tag-matching clips exist, the topic is dropped. Missing Pixabay access always stops the job.
FOOTAGE_AVOID=<path to an earlier footage.json> makes the quality-gate retry choose different clips."""
import json
import os
import re
import subprocess
import sys
import urllib.parse

import clip_judge

TOP_TAGS = 6
FALLBACK_TOP_TAGS = 2
CANDIDATES = 3          # inspect a small candidate set per Groq request
EXTRA_ROUNDS = 0        # do not broaden searches; drop topics without strict matches
SKIP_CLIP_JUDGE = os.environ.get("SKIP_GROQ_CLIP_CHECK", "").strip() == "1"
key = os.environ.get("PIXABAY_API_KEY", "")
log = []
os.makedirs("output/footage", exist_ok=True)
os.makedirs("work/judge", exist_ok=True)


def finish(code=0):
    open("output/footage/footage-status.txt", "w").write("\n".join(log) + "\n")
    print("\n".join(log))
    sys.exit(code)


if not key:
    log.append("SECRET MISSING: PIXABAY_API_KEY")
    finish(1)

script = json.load(open("output/script.json"))
scenes = script.get("scenes") or [{"visual": t, "fallback": "", "text": ""} for t in script["visual_terms"]]
topic = " ".join(re.findall(r"[a-z]+", str(script.get("topic_word") or "").lower()))
topic_label = script.get("title") or topic or "a science fact"

cache = {}


def search(q):
    if q in cache:
        return cache[q]
    url = "https://pixabay.com/api/videos/?" + urllib.parse.urlencode(
        {"key": key, "q": q, "per_page": 50, "safesearch": "true"})
    r = subprocess.run(["curl", "-sS", "-m", "60", "-w", "\n%{http_code}", url], capture_output=True, text=True)
    body, _, code = r.stdout.rpartition("\n")
    if r.returncode != 0 or code != "200":
        log.append("BLOCKED: Pixabay search '%s' -> HTTP %s %s" % (q, code, body[:150]))
        finish(1)
    try:
        cache[q] = json.loads(body).get("hits", [])
    except Exception:
        log.append("BLOCKED: Pixabay returned invalid JSON for search '%s'" % q)
        finish(1)
    return cache[q]


def best_file(hit):
    """Prefer a file no larger than about 2200 px on its long side (keeps downloads and renders fast)."""
    fallback = (None, None)
    for size in ("large", "medium", "small"):
        f = hit["videos"].get(size) or {}
        if not f.get("url"):
            continue
        if max(f["width"], f["height"]) <= 2200:
            return size, f
        if fallback[0] is None:
            fallback = (size, f)
    return fallback


def words_of(tag_text):
    return set(re.findall(r"[a-z]+", tag_text.lower()))


def top_words(hit, top):
    """Whole words from the clip's first tags only."""
    tags = [t for t in (hit.get("tags") or "").split(",")][:top]
    return words_of(" ".join(tags))


def has_word(words, w):
    w = w.lower()
    forms = {w, w + "s", w + "es"}
    if w.endswith("s"):
        forms.add(w[:-1])
    if w.endswith("es"):
        forms.add(w[:-2])
    return bool(forms & words)


# tags that mean the clip is not real footage of the subject (or is food, toys, rides, logos)
BAD = {"ai", "generated", "midjourney", "cartoon", "3d", "animation", "animated", "christmas", "santa",
       "bbq", "grill", "grilled", "barbecue", "restaurant", "cooking", "cooked", "recipe", "cuisine",
       "gourmet", "toy", "illustration", "logo", "intro", "render", "carousel", "fair", "fairground",
       "funfair", "festival", "ride", "amusement", "merry", "simulation"}

SKIP_WORDS = {"a", "an", "the", "of", "in", "on", "up", "with", "and"}
used = set()
avoid = os.environ.get("FOOTAGE_AVOID", "")
if avoid and os.path.exists(avoid):
    try:
        for c in json.load(open(avoid)):
            if c.get("id"):
                used.add(c["id"])
        log.append("Retry: avoiding %d clips from the first attempt" % len(used))
    except Exception:
        pass


def rank(query, must_words, top, seen):
    """All acceptable clips for a search, best first, as (score, hit, size, file)."""
    out = []
    for hit in search(query):
        if hit["id"] in used or hit["id"] in seen:
            continue
        if BAD & words_of(hit.get("tags") or ""):
            continue
        tw = top_words(hit, top)
        if must_words and not all(has_word(tw, w) for w in must_words):
            continue
        size, f = best_file(hit)
        if not f or not (4 <= hit.get("duration", 0) <= 40):
            continue
        portrait = f["height"] > f["width"]
        score = (3 if portrait else 0) + (2 if max(f["width"], f["height"]) >= 1280 else 0) \
            + min(hit.get("views", 0) / 100000.0, 1)
        out.append((score, hit, size, f))
    out.sort(key=lambda x: -x[0])
    return out


def add_unique(pool, ranked, label, limit):
    have = {p[1]["id"] for p in pool}
    for score, hit, size, f in ranked:
        if len(pool) >= limit:
            break
        if hit["id"] not in have:
            pool.append((score, hit, size, f, label))
            have.add(hit["id"])


def choose(pool, sentence, visual, scene_no, rnd):
    """Choose a clip; the one-video trial may skip Groq but never relaxes the tag filters."""
    if not pool:
        return None, "no candidate clips were found", "empty"
    if SKIP_CLIP_JUDGE:
        # This branch is enabled only by the dedicated one-run workflow input.
        # rank() has already required every subject/search word in the clip's first tags.
        return pool[0], "Groq clip judging skipped for the explicitly requested one-video trial", "skipped_trial"
    if not JUDGE.available:
        raise RuntimeError("Groq clip judging is unavailable: %s" % (JUDGE.note or "limit reached"))
    cands = []
    for k, p in enumerate(pool):
        hit, size, f = p[1], p[2], p[3]
        thumb = (hit["videos"].get(size) or {}).get("thumbnail") or f.get("thumbnail") \
            or "https://i.vimeocdn.com/video/%s_640x360.jpg" % hit.get("picture_id", "")
        path = "work/judge/s%d_r%d_%d.jpg" % (scene_no, rnd, k)
        if clip_judge.fetch_image(thumb, path):
            cands.append({"image": path, "tags": ", ".join((hit.get("tags") or "").split(",")[:6]), "pool_index": k})
    if not cands:
        raise RuntimeError("Could not download any candidate preview frame; refusing unchecked footage")
    res = JUDGE.judge(topic_label, sentence, visual, cands)
    if res is None:
        raise RuntimeError("Groq did not complete the clip check: %s" % (JUDGE.note or "no response"))
    if res["best"] == 0:
        return None, res["reason"], "none"
    return pool[cands[res["best"] - 1]["pool_index"]], res["reason"], "picked"


JUDGE = clip_judge.GroqJudge()
if SKIP_CLIP_JUDGE:
    log.append("WARNING: Groq per-clip visual checker SKIPPED for this one-video trial")
    log.append("Safety retained: strict Pixabay subject-tag matching, fact-check and finished-video quality gates")
else:
    log.append("Groq vision check: %s" % ("on (%s)" % clip_judge.MODEL_ID if JUDGE.available
                                          else "off (%s)" % JUDGE.note))
    if not JUDGE.available:
        log.append("BLOCKED: Groq visual approval is required; no unreviewed footage will be used")
        finish(1)


def checked_choose(pool, sentence, visual, scene_no, rnd):
    try:
        return choose(pool, sentence, visual, scene_no, rnd)
    except RuntimeError as exc:
        log.append("BLOCKED: %s" % exc)
        finish(1)

# first words that describe the subject rather than name it, so they can't be searched alone
ADJ_FIRST = {"blue", "red", "green", "yellow", "dark", "white", "black", "night", "close", "big", "small",
             "old", "hot", "cold", "slow", "fast", "golden", "bright"}

chosen = []
for i, sc in enumerate(scenes):
    visual = (sc.get("visual") or "").strip()
    fb = (sc.get("fallback") or "").strip()
    sentence = (sc.get("text") or "").strip()
    vwords = [w for w in re.findall(r"[a-z]+", visual.lower()) if w not in SKIP_WORDS]
    main = vwords[0] if vwords else ""
    # each attempt: (search query, words that must ALL be whole words among the clip's first tags, tags to look at, label)
    if topic:
        topic_words = topic.split()
        must = list(dict.fromkeys(vwords + topic_words))
        attempts = [(visual if all(w in vwords for w in topic_words) else topic + " " + visual, must, TOP_TAGS, "visual + topic")]
        # Search a scene-specific fallback before the broad topic-only query.
        # Groq still judges the preview against the original scene, so unrelated clips stay rejected.
        if fb and fb.casefold() != visual.casefold():
            attempts.append((fb, topic_words, TOP_TAGS, "scene fallback"))
    else:
        attempts = [(visual, [main], TOP_TAGS, "subject")] if vwords else []
        if len(vwords) > 1 and main in ADJ_FIRST:
            attempts = [(visual, vwords, TOP_TAGS, "all words")]
        elif len(vwords) > 1:
            attempts.insert(0, (visual, vwords, TOP_TAGS, "all words"))
        if fb:
            attempts.append((fb, [fb.lower()], FALLBACK_TOP_TAGS, "fallback"))

    seen, tried, pool = set(), [], []
    for q, must_words, top, label in attempts:
        tried.append(q)
        add_unique(pool, rank(q, must_words, top, seen), "%s '%s'" % (label, q), CANDIDATES)
        if len(pool) >= CANDIDATES:
            break
    seen |= {p[1]["id"] for p in pool}
    cand, reason, status = checked_choose(pool, sentence, visual, i, 0)

    rnd = 0
    while cand is None and rnd < EXTRA_ROUNDS and JUDGE.available:
        rnd += 1
        try:
            new_queries = JUDGE.improve_queries(topic_label, sentence, visual, reason, tried)
        except RuntimeError as exc:
            log.append("BLOCKED: improved-search service failed: %s" % exc)
            finish(1)
        if not new_queries:
            log.append("BLOCKED: improved-search service returned no new search phrases")
            finish(1)
        pool = []
        for q in new_queries:
            tried.append(q)
            qw = [w for w in re.findall(r"[a-z]+", q.lower()) if w not in SKIP_WORDS]
            # Groq judges the picture, so the tag rule is relaxed: the search's first word within the first 10 tags
            sub = []
            add_unique(sub, rank(q, qw[:1], 10, seen), "improved search '%s'" % q, 2)
            for item in sub:
                if len(pool) < CANDIDATES:
                    pool.append(item)
        seen |= {p[1]["id"] for p in pool}
        log.append("scene %d round %d: Groq said '%s'; new searches: %s" % (i, rnd + 0, reason, ", ".join(new_queries)))
        cand, reason, status = checked_choose(pool, sentence, visual, i, rnd)

    if cand is None and not SKIP_CLIP_JUDGE and not JUDGE.available:
        log.append("BLOCKED: Groq became unavailable before the scene could complete all search rounds")
        finish(1)

    if cand is None:
        why = reason or "no clip passed the tag check"
        log.append("scene %d: NO FITTING CLIP for '%s' (%s)" % (i, visual, why))
        chosen.append({"scene": i, "term": visual, "found": False, "sentence": sentence, "judge_reason": why,
                       "judge_status": status, "searches_tried": tried})
        continue
    score, hit, size, f, how = cand
    used.add(hit["id"])
    chosen.append({
        "scene": i, "term": visual, "found": True, "matched_by": how, "tag_checked": True,
        "judge_status": status, "judge_reason": reason, "rounds": rnd,
        "id": hit["id"], "tags": hit.get("tags"), "page_url": hit["pageURL"], "creator": hit.get("user"),
        "duration": hit["duration"], "size_label": size,
        "width": f["width"], "height": f["height"], "bytes": f.get("size"), "url": f["url"],
    })
    log.append("scene %d '%s' -> clip %s (%dx%d, %ss) via %s | %s%s | first tags: %s" % (
        i, visual, hit["id"], f["width"], f["height"], hit["duration"], how, status,
        (" (" + reason + ")") if reason else "", ", ".join((hit.get("tags") or "").split(",")[:TOP_TAGS])))

json.dump(chosen, open("output/footage/footage.json", "w"), indent=2)
found = sum(1 for c in chosen if c["found"])
failed = [c for c in chosen if not c["found"]]
log.insert(1, "Groq vision calls: %d (model used: %s)" % (JUDGE.calls, JUDGE.used_model or "none"))
log.insert(0, "Clips found: %d of %d scenes (topic word: %s)" % (found, len(scenes), topic or "none"))

if failed:
    json.dump({"failed_scenes": [{"scene": c["scene"], "sentence": c.get("sentence", ""), "visual": c["term"],
                                  "reason": c.get("judge_reason", ""), "searches_tried": c.get("searches_tried", [])}
                                 for c in failed]},
              open("output/footage/drop.json", "w"), indent=2)
    log.insert(0, "TOPIC DROPPED: %d scene(s) had no fitting clip after the search rounds" % len(failed))
    finish(3)
finish(0 if found >= 3 else 1)
