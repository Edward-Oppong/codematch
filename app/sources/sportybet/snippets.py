"""Console code the user runs on SportyBet's own page, in their own browser.

SportyBet refuses requests that don't come from a real browser session, so the app never contacts it.
Instead it writes small scripts: the user pastes one into the browser console on sportybet.com, it fetches
the data (one request every 1.5 seconds) and downloads it as a file, and the user uploads that file here.

SportyBet replaces the page's fetch() with a wrapper that rewrites addresses, so the scripts borrow an
untouched fetch from a blank frame.
"""
import json
import re

BASE = "https://www.sportybet.com/api/gh"
EVENT_API = BASE + "/factsCenter/event"
LEAGUE_API = BASE + "/factsCenter/pcEvents"
DIRECTORY_API = BASE + "/factsCenter/popularAndSportList?sportId=sr%3Asport%3A1"
BASKETBALL_DIRECTORY_API = BASE + "/factsCenter/popularAndSportList?sportId=sr%3Asport%3A2"
BASKETBALL_OUTRIGHT_API = BASE + "/factsCenter/outrightEvents?sportId=sr:sport:2"
CODE_API = BASE + "/orders/share/"
HUB_API = BASE + "/orders/bookingCode/filter"     # the list behind sportybet.com/gh/m/code-hub/codes

# SportyBet's own list page asks for 1,18,10,29,11,26,36,14. The same request also accepts team totals,
# bookings and corners (tested on the Premier League, Oct 2026), so a league import carries all three families.
LIST_MARKETS = ("1,18,10,29,11,26,36,14,"      # list-page defaults
                "19,20,"                        # home / away goal totals
                "139,136,900304,900305,"        # bookings: total, 1X2, home, away
                "166,162,900300,900301")        # corners: total, 1X2, home, away
# Basketball list markets: Winner (incl. OT), Handicap (incl. OT), Total (incl. OT), Team Totals, Odd/Even,
# Regular-time 1X2/DNB/Total, 1H/2H lines, and Quarter 1X2/Total/DNB/Handicap.
BASKETBALL_LIST_MARKETS = "219,223,225,227,228,229,1,11,18,60,64,66,68,83,86,88,90,235,236,302,303"
PAUSE_MS = 150


def _fname(prefix, ident):
    return f"{prefix}_{re.sub(r'[^A-Za-z0-9]+', '_', ident).strip('_')}.json"


class Snippet(str):
    """Console code (the string itself) that also carries its list of requests, so the same fetch can be
    handed to the CodeMatch bookmark button instead."""
    requests: list = []
    label: str = ""


def fetch_snippet(requests_, filename):
    """requests_ = [{'label', 'url', 'body' (optional, for POST)}]. Saves every OK response in one file."""
    reqs = json.dumps(requests_, indent=None)
    code = f"""{{
const frame = document.body.appendChild(document.createElement("iframe"));
frame.style.display = "none";
const cleanFetch = frame.contentWindow.fetch.bind(window);
const headers = {{ clientid: "web", operid: "3", platform: "web" }};
const reqs = {reqs};
const out = [];
for (const [i, q] of reqs.entries()) {{
  const opts = q.body
    ? {{ method: "POST", credentials: "include", headers: {{ ...headers, "content-type": "application/json" }}, body: q.body }}
    : {{ credentials: "include", headers }};
  try {{
    const r = await cleanFetch(q.url, opts);
    const t = await r.text();
    console.log((i + 1) + "/" + reqs.length, q.label, "status", r.status);
    if (r.ok) out.push(t);
  }} catch (e) {{ console.log((i + 1) + "/" + reqs.length, q.label, "failed:", e.message); }}
  if (i < reqs.length - 1) await new Promise(res => setTimeout(res, {PAUSE_MS}));
}}
if (out.length) {{
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([out.join("\\n")], {{ type: "application/json" }}));
  a.download = "{filename}";
  a.click();
}}
console.log("saved", out.length, "of", reqs.length, "responses to {filename}");
}}"""
    snip = Snippet(code)
    snip.requests = requests_
    snip.label = requests_[0]["label"] if len(requests_) == 1 else f"{len(requests_)} requests"
    return snip


def leagues_snippet(leagues, sport_id="sr:sport:1"):
    """leagues = [(tournament_id, name)]. One request per league."""
    mkts = BASKETBALL_LIST_MARKETS if sport_id == "sr:sport:2" else LIST_MARKETS
    prefix = "bb_league" if sport_id == "sr:sport:2" else "league"
    multi = f"bb_leagues_{len(leagues)}.json" if sport_id == "sr:sport:2" else f"leagues_{len(leagues)}.json"
    reqs = [{"label": name or tid, "url": LEAGUE_API,
             "body": json.dumps([{"sportId": sport_id, "marketId": mkts, "tournamentId": [[tid]]}])}
            for tid, name in leagues]
    fname = _fname(prefix, leagues[0][0]) if len(leagues) == 1 else multi
    return fetch_snippet(reqs, fname)


def basketball_leagues_snippet(leagues):
    """leagues = [(tournament_id, name)] for basketball (sr:sport:2)."""
    return leagues_snippet(leagues, sport_id="sr:sport:2")


def events_snippet(games):
    """games = [(event_id, label)]. Full market list for each game."""
    reqs = [{"label": label or eid, "url": f"{EVENT_API}?productId=3&eventId={eid.replace(':', '%3A')}"}
            for eid, label in games]
    fname = _fname("game", games[0][0]) if len(games) == 1 else f"games_{len(games)}.json"
    return fetch_snippet(reqs, fname)


def codes_snippet(codes):
    reqs = [{"label": c, "url": CODE_API + c} for c in codes]
    return fetch_snippet(reqs, _fname("code", codes[0]) if len(codes) == 1 else f"codes_{len(codes)}.json")


def hub_snippet(days=3, pages=3, odds=(1, None), legs=(1, 50), today=None):
    """Code Hub lists: the most popular shared codes for the next `days` days (today included), `pages` pages of
    about 20 codes each. Each list already holds every code's picks with odds and probabilities, so this is the whole
    fetch. The body copies what SportyBet's own Code Hub page sends; 'i' is taken to be the page number."""
    import datetime
    today = today or datetime.datetime.now(datetime.timezone.utc).date()
    midnight = lambda d: int(datetime.datetime(d.year, d.month, d.day, tzinfo=datetime.timezone.utc).timestamp())
    days_ = [midnight(today + datetime.timedelta(days=k)) for k in range(max(1, min(days, 7)))]
    lo, hi = odds
    body = lambda i: json.dumps({"defaultList": True, "featureCodeMarket": "NON_BB",
                                 "foldsFilter": [int(legs[0]), int(legs[1])], "i": i,
                                 "oddsFilter": [max(1, int(lo or 1)), -int(-(hi or 2147483647) // 1)],
                                 "sortBy": {"index": 0, "field": "popularity", "order": "desc"},
                                 "timeFilter": days_})
    reqs = [{"label": f"Code Hub page {i + 1}", "url": HUB_API, "body": body(i)} for i in range(max(1, min(pages, 10)))]
    return fetch_snippet(reqs, f"codehub_{today.isoformat()}.json")


MAKE_API = BASE + "/orders/share"


def make_code_requests(selections, part=None):
    """The request that asks SportyBet to turn picks into a booking code. selections = [{eventId, marketId,
    specifier, outcomeId}]: the same fields SportyBet uses when it describes a code. It only creates a code; it
    never places a bet. part: (i, k) when this is code i of k made in one go."""
    sels = [{"eventId": s["eventId"], "marketId": s["marketId"], "specifier": s.get("specifier") or None,
             "outcomeId": s["outcomeId"]} for s in selections]
    which = f"make booking code {part[0]} of {part[1]}" if part and part[1] > 1 else "make a booking code"
    return [{"label": f"{which} ({len(sels)} pick{'s' if len(sels) != 1 else ''})",
             "url": MAKE_API, "body": json.dumps({"selections": sels})}]


def split_evenly(items, per):
    """items in ceil(len / per) runs of near-equal size, in order: 51 picks at 50 a code become 26 and 25."""
    if not items:
        return []
    k = -(-len(items) // max(1, per))
    size, extra = divmod(len(items), k)
    out, i = [], 0
    for j in range(k):
        n = size + (1 if j < extra else 0)
        out.append(items[i:i + n])
        i += n
    return out


def directory_snippet():
    return fetch_snippet([{"label": "league directory", "url": DIRECTORY_API}], "league_directory.json")


def basketball_directory_snippet():
    return fetch_snippet([
        {"label": "basketball league directory", "url": BASKETBALL_DIRECTORY_API},
        {"label": "basketball outright tournaments", "url": BASKETBALL_OUTRIGHT_API},
    ], "basketball_directory.json")


# ---------- Sportradar GISMO stats snippets ----------
# SportyBet's stats widget loads from lmt.fn.sportradar.com.  The session token
# in the URL is time-limited (usually 10 min TTL) and tied to the user's browser
# session, so the bookmarklet grabs it live from the page's existing XHR calls.
#
# The token is captured by injecting a small XHR observer before the first fetch.
# stats_team_lastx gives: last ~20 results + rolling form index (3/5/7/9 windows).
# stats_versus_recent gives: head-to-head recent results.
# stats_season_standings gives: live league table.

SPORTRADAR_BASE = "https://lmt.fn.sportradar.com/common/en/Etc:UTC/gismo"


def sportradar_team_stats_snippet(team_uids, sr_token):
    """Fetch Sportradar stats_team_lastx for a list of team UIDs.

    team_uids: list of Sportradar unique team IDs (integers or strings).
    sr_token:  the ?T=... query string captured from the page, e.g. 'exp=...~hmac=...'
               (without the leading '?T=').

    Returns a Snippet whose JavaScript fetches each team's last-X stats and
    saves the concatenated JSON responses as 'sportradar_stats_{n}.json'.
    The app's importer recognises these by their 'queryUrl' field.
    """
    reqs = [
        {"label": f"sr:stats team {uid}",
         "url": f"{SPORTRADAR_BASE}/stats_team_lastx/{uid}?T={sr_token}"}
        for uid in team_uids
    ]
    fname = (f"sportradar_stats_{team_uids[0]}.json" if len(team_uids) == 1
             else f"sportradar_stats_{len(team_uids)}.json")
    return fetch_snippet(reqs, fname)


def sportradar_h2h_snippet(uid1, uid2, sr_token):
    """Fetch head-to-head stats between two Sportradar team UIDs."""
    reqs = [{"label": f"sr:h2h {uid1} vs {uid2}",
             "url": f"{SPORTRADAR_BASE}/stats_versus_recent/{uid1}/{uid2}?T={sr_token}"}]
    return fetch_snippet(reqs, f"sportradar_h2h_{uid1}_{uid2}.json")


def sportradar_standings_snippet(season_id, sr_token):
    """Fetch the current league table for a Sportradar season ID (season_livetable)."""
    reqs = [{"label": f"sr:standings {season_id}",
             "url": f"{SPORTRADAR_BASE}/season_livetable/{season_id}?T={sr_token}"}]
    return fetch_snippet(reqs, f"sportradar_standings_{season_id}.json")


def sportradar_auto_snippet():
    """Console snippet for a SportyBet match page: finds any Sportradar GISMO
    requests already loaded by SportyBet's Statistics/Standings widget via
    performance.getEntriesByType('resource'), re-fetches them cleanly, and
    downloads them as sportradar_page_stats.json for upload to CodeMatch."""
    code = r"""{
const frame = document.body.appendChild(document.createElement("iframe"));
frame.style.display = "none";
const cleanFetch = frame.contentWindow.fetch.bind(window);
const urls = [...new Set(
  performance.getEntriesByType("resource")
    .map(e => e.name)
    .filter(u => (u.includes("lmt.fn.sportradar.com") || u.includes("widgets.fn.sportradar.com")) && /(stats_team_lastx|stats_team_usuallineup|stats_versus_recent|stats_team_versusrecent|stats_season_standings|season_livetable|stats_season_tables|stats_match_stats|stats_season_uniqueteamstats|stats_season_overunder|stats_season_topgoals|stats_season_teamdisciplinary|stats_season_teamscoringconceding|match_info|match_funfacts|match_squads|match_detailsextended|match_timeline|stats_match_situation)/.test(u))
)];
if (!urls.length) {
  console.log("No Sportradar stats URLs found yet. Click the Statistics / Standings tab on this match page first, then run again.");
} else {
  const out = [];
  for (const [i, u] of urls.entries()) {
    try {
      const r = await cleanFetch(u);
      const t = await r.text();
      console.log((i + 1) + "/" + urls.length, u.split("/gismo/")[1]?.split("?")[0], "status", r.status);
      if (r.ok) out.push(t);
    } catch (e) { console.log("failed:", e.message); }
  }
  if (out.length) {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([out.join("\n")], { type: "application/json" }));
    a.download = "sportradar_page_stats.json";
    a.click();
  }
  console.log("saved", out.length, "of", urls.length, "Sportradar responses");
}
frame.remove();
}"""
    snip = Snippet(code)
    snip.requests = []
    snip.label = "Sportradar page stats"
    return snip


# ---------- the CodeMatch bookmark button ----------
# A bookmarklet the user drags to the bookmarks bar once. Clicked on sportybet.com, it asks the CodeMatch app on
# this computer what to fetch, fetches it with the user's own SportyBet session, and posts each response back.
# On a match page with nothing queued, it fetches that game. Everything it sends goes to the user's own app.
BUTTON_VERSION = "10"     # raise when the bookmark's code changes, so the app can ask for a fresh one
# v10: stays on the SportyBet tab after a fetch and runs what the app asks for next, so one click serves the whole session; a fetch can go on with a
#      second round (the games of your leagues after the calendar, the code after its odds were checked)
# v9: fetches the odds and the stats on one click
# v8: opens the stats of a match page itself to get the pass, sends stats requests to the address the pass came from, and
#     gets a new pass when a saved one is refused
# v7: counts stats in a stats-only fetch correctly, and stops at once when the fetch was reset in CodeMatch
# v6: share & cache Sportradar session token via bridge + drain dynamically queued sr_gismo stats across workers
BOOKMARKLET = r"""(async()=>{const A=%(base)s,K=%(key)s,V=%(version)s,d=document,P=40,C=4;
let b=d.getElementById("cm-box");if(!b){b=d.body.appendChild(d.createElement("div"));b.id="cm-box"}
b.style.cssText="position:fixed;z-index:2147483647;right:16px;bottom:16px;max-width:380px;padding:12px 16px;border-radius:10px;background:#16211c;color:#f2f4f1;font:14px/1.45 system-ui,sans-serif;box-shadow:0 8px 28px rgba(0,0,0,.35)";
const say=t=>{b.textContent="CodeMatch: "+t};
if(!location.hostname.includes("sportybet.com")){say("Please click this bookmark on SportyBet (sportybet.com)! On CodeMatch, click 'Fetch with CodeMatch button' first, which opens SportyBet, then click this bookmark there.");return}
const f=d.body.appendChild(d.createElement("iframe"));f.style.display="none";
const F=f.contentWindow.fetch.bind(window),H={clientid:"web",operid:"3",platform:"web"};
const post=(p,body)=>F(A+p+(p.includes("?")?"&":"?")+"k="+K,{method:"POST",headers:{"content-type":"text/plain"},body});
const srUrlRe=/(stats_team_lastx|stats_team_usuallineup|stats_versus_recent|stats_team_versusrecent|stats_season_standings|season_livetable|stats_season_tables|stats_match_stats|stats_season_uniqueteamstats|stats_season_overunder|stats_season_topgoals|stats_season_teamdisciplinary|stats_season_teamscoringconceding|match_info|match_funfacts|match_squads|match_detailsextended|match_timeline|stats_match_situation)/;
const W=t=>new Promise(r=>setTimeout(r,t));performance.setResourceTimingBufferSize(9999);
const isSrHost=u=>u.includes("lmt.fn.sportradar.com")||u.includes("widgets.fn.sportradar.com");
const srSeen=()=>performance.getEntriesByType("resource").map(e=>e.name).filter(u=>isSrHost(u)&&u.includes("/gismo/"));
const srUrls=srSeen().filter(u=>srUrlRe.test(u));
const sr=srUrls.length?[...new Set(srUrls)].map(u=>({label:"stats: "+(u.split("/gismo/")[1]||"sr").split("?")[0],url:u,sr_gismo:true})):[];
let tok="",base="",bad0="";
const grab=()=>{for(const u of srSeen().reverse()){const t=new URL(u).searchParams.get("T");if(t&&t!==bad0){tok=t;base=u.split("/gismo/")[0]+"/gismo";return true}}return false};
const srq=()=>tok?"&srt="+encodeURIComponent(tok)+(base?"&srb="+encodeURIComponent(base):""):"";
const openStats=async()=>{if(grab())return;if(!/sr:match:\d+/.test(decodeURIComponent(location.pathname)))return;
const T=e=>(e.textContent||"").trim().toLowerCase(),see=e=>e.getClientRects().length,all=[...d.querySelectorAll("body *")].filter(e=>!b.contains(e)),named=t=>all.filter(e=>T(e)===t&&see(e)).pop(),c=named("change match");let k;
if(c){const r=c.getBoundingClientRect(),y=r.top+r.height/2;for(let p=c.parentElement,i=0;p&&!k&&i<6;p=p.parentElement,i++)k=[...p.querySelectorAll("*")].filter(e=>{const q=e.getBoundingClientRect();return see(e)&&!T(e)&&q.width>7&&q.width<61&&q.height<61&&q.left>r.right+40&&Math.abs(q.top+q.height/2-y)<30}).sort((m,n)=>m.getBoundingClientRect().right-n.getBoundingClientRect().right).pop()}
k=k||named("stats");if(!k)return;
k.dispatchEvent(new MouseEvent("click",{bubbles:true,cancelable:true,view:window}));
for(let i=0;i<100&&!grab();i++)await W(250)};
grab();
let keep=12000;
const me=window.cmRun=(window.cmRun||0)+1,live=()=>window.cmRun===me,mid=()=>decodeURIComponent(location.pathname).match(/sr:match:\d+/);
const job=async(j,extra)=>{
if(!tok&&j.sr_token){tok=j.sr_token;base=j.sr_base||""}
let pass=!tok&&j.want_stats?openStats():Promise.resolve(),renewed=0;
let bad=0,srSkipped=0,idx=0,mainDone=0,mainTotal=j.requests.filter(q=>!q.sr_gismo).length,srDone=0;const R=[...j.requests,...extra];
const worker=async()=>{while(idx<R.length){const i=idx++,q=R[i];
say(q.sr_gismo?("stats "+(++srDone)+"/"+(R.length-mainTotal)+": "+q.label):((++mainDone)+" of "+mainTotal+": "+q.label));
try{
let url=q.url,r;const isSr=isSrHost(url);
if(q.sr_gismo){await pass;if(!tok){srSkipped++;continue}
const at=()=>(base||url.split("/gismo/")[0]+"/gismo")+"/"+url.split("/gismo/")[1].split("?")[0]+"?T="+tok;
let used=tok;r=await F(at());
if((r.status===401||r.status===403)&&tok===used&&!renewed){renewed=1;bad0=used;tok="";pass=(async()=>{await post("bridge/import?badpass=1","");await openStats()})()}
if(r.status===401||r.status===403){await pass;if(!tok){srSkipped++;continue}if(tok!==used)r=await F(at())}}
else r=await F(url,q.body?{method:"POST",credentials:"include",headers:{...H,"content-type":"application/json"},body:q.body}:{credentials:"include",headers:H});
const t=await r.text();
if(!r.ok){bad++;await post("bridge/import?job="+j.id+"&refused="+r.status+"&label="+encodeURIComponent(q.label),t.slice(0,300))}
else{
try{const res=await post("bridge/import?job="+j.id+srq(),t);
const x=await res.json();
if(x.stopped){idx=R.length;continue}
if(x.add&&x.add.length){for(const a of x.add){if(!a.sr_gismo)mainTotal++;R.push(a)}}
}catch(e){bad++}
}}catch(e){bad++}
if(idx<R.length&&!d.hidden)await W(P)}};
let s;
for(;;){while(idx<R.length)await Promise.all(Array.from({length:Math.min(C,R.length-idx)},worker));
say("checking what came in...");
s=await(await post("bridge/done?job="+j.id+"&failed="+bad,"")).json();
if(!s.add||!s.add.length)break;
mainTotal+=s.add.filter(q=>!q.sr_gismo).length;R.push(...s.add)}
return s.summary+(bad?" "+bad+" request"+(bad>1?"s":"")+" failed.":"")+(srSkipped?" The stats need one more step: open any match, click the chart icon beside its name (Stats on the phone site), then click CodeMatch again.":"")};
try{say("asking the app what to fetch...");
let j=await(await F(A+"bridge/job?v="+V+"&k="+K+srq())).json(),last="";
if(!j.requests||!j.requests.length){const m=mid();
if(!m&&!sr.length)last=j.message||"connected.";
else j={id:"",requests:m?[{label:"this game",url:location.origin+"/api/gh/factsCenter/event?productId=3&eventId="+encodeURIComponent(m[0])}]:[]}}
if(!last)last="done. "+await job(j,sr);
let miss=0;const t0=Date.now();
while(live()&&Date.now()-t0<288e5){say(last+" Go back to the CodeMatch tab and leave this one open: what you press there runs here by itself.");
try{const r=await F(A+"bridge/wait?v="+V+"&k="+K+"&m="+(mid()?1:0)+srq());if(!r.ok)throw Error(r.status);
let x=await r.json();miss=0;if(live()&&x.offer)x=await(await post("bridge/take?job="+x.offer,"")).json();if(live()&&x.requests&&x.requests.length)last="done. "+await job(x,[])}
catch(e){if(++miss>40){last="CodeMatch stopped answering. Start it, then click this bookmark again.";break}await W(3000)}}
if(live()){keep=36e5;say(last.startsWith("CodeMatch")?last:"stopped waiting. Click this bookmark again when you need it.")}else keep=0}
catch(e){keep=30000;say("couldn't reach the app at "+A+". Is CodeMatch running on this computer? If the browser asks to access devices on your local network, choose Allow. ("+e.message+")")}
finally{f.remove();if(live())setTimeout(()=>{if(live())b.remove()},keep)}})();"""


def bookmarklet(base_url, key):
    """The javascript: link for the bookmarks bar, pointing at this app with this app's secret key."""
    from urllib.parse import quote
    code = BOOKMARKLET % {"base": json.dumps(base_url.rstrip("/") + "/"), "key": json.dumps(key),
                          "version": json.dumps(BUTTON_VERSION)}
    return "javascript:" + quote(code, safe="(){}[];,.=:+-*/!?&|<>'\"_$")
