"""Pick the next topic, research it with Tavily, and start the script generator.
Runs on a schedule (see .github/workflows/daily.yml). Keeps data/topics.json up to date:
- never picks the same topic twice
- when fewer than MIN_READY topics are Ready, asks DeepSeek for new ones
Writes output/pick-context.json (topic id, topic, drops in a row) so later steps know which topic a video belongs to.
Needs GONKA_API_KEY, TAVILY_API_KEY and GH_TOKEN."""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

TOPICS = "data/topics.json"
MIN_READY = 4
NEW_PER_REFILL = 12
DROPS = int(os.environ.get("DROPS") or 0)
GONKA_URL = "https://hskyauefqcgbvgvxkluj.supabase.co/functions/v1/gonka/chat/completions"
MODEL = "deepseek-ai/DeepSeek-V4-Flash-0731"
GOOD_DOMAINS = [
    "nasa.gov", "noaa.gov", "nih.gov", "cdc.gov", "usgs.gov", "esa.int", "who.int", "si.edu", "smithsonianmag.com",
    "nature.com", "science.org", "scientificamerican.com", "nationalgeographic.com", "britannica.com", "bbc.com",
    "livescience.com", "sciencenews.org", "newscientist.com", "space.com", "nhm.ac.uk", "amnh.org", "royalsociety.org",
    "mit.edu", "harvard.edu", "stanford.edu", "berkeley.edu", "ox.ac.uk", "cam.ac.uk", "wikipedia.org",
]
log = []


def say(msg):
    log.append(msg)
    print(msg, flush=True)


def load_topics():
    return json.load(open(TOPICS))


def save_topics(items):
    json.dump(items, open(TOPICS, "w"), indent=2, ensure_ascii=False)
    open(TOPICS, "a").write("\n")


def next_id(items):
    nums = [int(t["id"][1:]) for t in items if t["id"][1:].isdigit()]
    return "T%03d" % ((max(nums) if nums else 0) + 1)


def add_new_topics(items, new):
    seen = {t["topic"].strip().lower() for t in items}
    added = 0
    for n in new:
        topic, query = str(n.get("topic", "")).strip(), str(n.get("query", "")).strip()
        if not topic or not query or topic.lower() in seen:
            continue
        seen.add(topic.lower())
        items.append({"id": next_id(items), "topic": topic, "query": query, "status": "Ready"})
        added += 1
    return added


def parse_array(content):
    obj, _ = json.JSONDecoder().raw_decode(content[content.find("["):])   # first complete array only
    return obj


def post_json(url, payload, headers, timeout=180):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=dict(headers, **{"Content-Type": "application/json"}))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": type(e).__name__}


def ask_deepseek(system, user):
    key = os.environ.get("GONKA_API_KEY", "")
    for attempt in range(5):
        code, resp = post_json(GONKA_URL, {"model": MODEL, "max_tokens": 8000, "messages": [
            {"role": "system", "content": system}, {"role": "user", "content": user}]},
            {"Authorization": "Bearer " + key})
        if code == 200:
            return resp["choices"][0]["message"]["content"]
        say("DeepSeek answered %s, retrying" % code)
        time.sleep(20)
    return None


def refill(items):
    existing = "\n".join("- " + t["topic"] for t in items)
    system = ("You suggest topics for a YouTube Shorts channel called Amazing Facts Explained: short, surprising, true facts "
              "from science, nature, space, the human body, animals, weather, food, history and technology. Each topic must be "
              "specific, checkable on reputable sites (NASA, NOAA, NIH, Smithsonian, universities, science magazines), safe for "
              "all ages, and not a myth that needs debunking unless the topic is the debunking. Spread them over different areas. "
              "Prefer topics about things a camera can film (animals, weather, space, plants, machines, places), because the video "
              "is built from real stock footage. "
              "Output only a JSON array of %d objects: {\"topic\": a short title phrased as a surprising fact or why/how question, "
              "\"query\": a search query of 4 to 9 words that would find reliable sources about it}. Keep your private "
              "reasoning short." % NEW_PER_REFILL)
    content = ask_deepseek(system, "Topics already used or queued (do not repeat or closely copy any of them):\n" + existing)
    if not content:
        say("Could not get new topics from DeepSeek")
        return 0
    try:
        added = add_new_topics(items, parse_array(content))
    except Exception as e:
        say("Could not read the new topics (%s)" % type(e).__name__)
        return 0
    say("Added %d new topics" % added)
    return added


def research(query):
    key = os.environ.get("TAVILY_API_KEY", "")
    for label, domains in (("reputable sites", GOOD_DOMAINS), ("any site", None)):
        payload = {"query": query, "search_depth": "basic", "max_results": 5}
        if domains:
            payload["include_domains"] = domains
        code, resp = post_json("https://api.tavily.com/search", payload, {"Authorization": "Bearer " + key}, 60)
        results = [r for r in resp.get("results", []) if r.get("content")] if code == 200 else []
        if code != 200:
            say("Tavily answered %s for the %s search" % (code, label))
        if len(results) >= 2:
            return label, results
        say("Only %d results from %s" % (len(results), label))
    return None, []


def main():
    items = load_topics()
    ready = [t for t in items if t["status"] == "Ready"]
    if len(ready) < MIN_READY:
        say("Only %d topics Ready, asking for more" % len(ready))
        refill(items)
        save_topics(items)
    for attempt in range(3):
        ready = [t for t in items if t["status"] == "Ready"]
        if not ready:
            say("No topics left")
            sys.exit(1)
        t = ready[0]
        label, results = research(t["query"])
        if not results:
            t["status"] = "No good sources"
            save_topics(items)
            say("%s skipped: no usable sources" % t["id"])
            continue
        facts = "\n\n".join("Source: %s\n%s" % (r["url"], r["content"].strip()) for r in results)[:9000]
        say("Picked %s: %s (%d sources from %s)" % (t["id"], t["topic"], len(results), label))
        os.makedirs("output", exist_ok=True)
        json.dump({"id": t["id"], "topic": t["topic"], "drops": DROPS}, open("output/pick-context.json", "w"))
        command = ["gh", "workflow", "run", "script-generator.yml", "--ref", "main",
                   "-f", "topic=" + t["topic"], "-f", "facts=" + facts]
        visual_check = os.environ.get("VIDEO_VISUAL_CHECK", "checked").strip()
        if visual_check == "skip_for_one_trial":
            command.extend(["-f", "visual_check=skip_for_one_trial"])
        r = subprocess.run(command, capture_output=True, text=True)
        if r.returncode != 0:
            say("Could not start the script generator: %s" % r.stderr.strip()[-300:])
            sys.exit(1)
        t["status"] = "Used"
        t["picked_at"] = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
        t["sources"] = [x["url"] for x in results]
        save_topics(items)
        say("Script generator started")
        return
    say("No topic had usable sources")
    sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    finally:
        os.makedirs("output", exist_ok=True)
        open("output/pick-status.txt", "w").write("\n".join(log) + "\n")
