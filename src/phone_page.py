"""The page a phone opens for a station stream (docs/plans/listening-room-ph.md, criteria 7-12).

`render` returns the HTML of GET /stream/<station>/?token=…: the room's name and still, the station, the track now
playing, an <audio> element on the full or music stream, the choice between the two, and how many listen. Every
value is in the HTML, so the page is right without scripts; its script only follows state.json and makes the
controls larger. Pure text in, text out: the service (mcp_service.py) decides who may read it.

What keeps it safe to serve under an address that carries a listener token:
- every value is escaped, and nothing a desktop sent is ever markup, a style or a script;
- every address is relative to the page (the stream, state.json, the picture): no other origin, no other route;
- the token is only in addresses, never in the text;
- the Content-Security-Policy (`policy`) allows the page's own origin and the one inline style and script that
  carry this answer's nonce, and nothing else.
"""
import html
import urllib.parse

VARIANTS = {'full': 'With the presenter', 'music': 'Music only'}
PICTURE = 'picture'
STATE = 'state.json'
MAX_STILL = 1024 * 1024
ROOM_NAME = 100


def policy(nonce):
    return ("default-src 'none'; img-src 'self'; media-src 'self'; connect-src 'self'; "
            "style-src 'nonce-%s'; script-src 'nonce-%s'; base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'none'" % (nonce, nonce))


def picture_type(data):
    """The media type of a still picture by its first bytes (JPEG or PNG), or None: nothing else is served."""
    if data[:3] == b'\xff\xd8\xff':
        return 'image/jpeg'
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        return 'image/png'
    return None


def state(status, room):
    """What state.json answers: the listener's view of its station, and nothing of the desktop."""
    return {'station': status.get('station') or '', 'room': room or '', 'title': status.get('title') or '',
            'artist': status.get('artist') or '', 'listeners': int(status.get('listeners') or 0),
            'playing': bool(status.get('playing'))}


STYLE = '''
:root{color-scheme:dark;--ink:#f3efe6;--soft:rgba(243,239,230,.72);--line:rgba(243,239,230,.22)}
*{box-sizing:border-box}
html,body{margin:0;min-height:100%;background:#12141a;color:var(--ink);
font:17px/1.45 ui-rounded,"Cantarell","Segoe UI",system-ui,sans-serif;-webkit-text-size-adjust:100%}
body{min-height:100vh;min-height:100dvh;display:flex}
.still{position:fixed;inset:0;margin:0;z-index:0;background:radial-gradient(120% 90% at 20% 0%,#39425c 0%,#1b1e29 55%,#101117 100%)}
.still img{width:100%;height:100%;object-fit:cover;display:block}
.still::after{content:"";position:absolute;inset:0;
background:linear-gradient(180deg,rgba(10,11,15,.10) 0%,rgba(10,11,15,.28) 42%,rgba(10,11,15,.90) 100%)}
main{position:relative;z-index:1;flex:1;display:flex;flex-direction:column;justify-content:flex-end;gap:.35rem;
width:100%;max-width:34rem;margin:0 auto;
padding:1.5rem 1.5rem calc(1.75rem + env(safe-area-inset-bottom))}
.room{margin:0;font-size:.82rem;letter-spacing:.14em;text-transform:uppercase;color:var(--soft)}
h1{margin:.1rem 0 0;font-size:1.9rem;line-height:1.15;font-weight:650;overflow-wrap:anywhere}
.artist{margin:0;font-size:1.1rem;color:var(--soft);overflow-wrap:anywhere}
.station{margin:.35rem 0 0;font-size:.95rem;color:var(--soft)}
audio{width:100%;margin-top:1.1rem}
.controls{display:none;align-items:center;gap:1rem;margin-top:1.1rem}
.js .controls{display:flex}
.js audio{display:none}
#play{flex:none;width:4.5rem;height:4.5rem;border-radius:50%;border:0;background:var(--ink);color:#14161c;
font:inherit;font-size:1rem;font-weight:650;cursor:pointer}
#play:active{transform:scale(.97)}
#level{flex:1;min-width:0;accent-color:var(--ink)}
.choice{display:flex;gap:.5rem;margin-top:1.1rem}
.choice a{flex:1;text-align:center;padding:.6rem .5rem;border:1px solid var(--line);border-radius:999px;
color:var(--ink);text-decoration:none;font-size:.95rem}
.choice a[aria-current]{background:rgba(243,239,230,.16);border-color:transparent}
.foot{margin:1rem 0 0;font-size:.85rem;color:var(--soft)}
.note{margin:.6rem 0 0;font-size:.95rem}
[hidden]{display:none!important}
a:focus-visible,button:focus-visible,input:focus-visible{outline:2px solid var(--ink);outline-offset:3px}
@media (prefers-reduced-motion:reduce){#play:active{transform:none}}
'''

SCRIPT = '''
(function () {
  'use strict';
  var token = new URLSearchParams(location.search).get('token') || '';
  var query = '?token=' + encodeURIComponent(token);
  var byId = function (id) { return document.getElementById(id); };
  var audio = byId('player'), play = byId('play'), level = byId('level'), note = byId('note');
  var variant = audio.getAttribute('data-variant'), wanted = false, ended = false, quietSince = 0, retry = null;
  document.documentElement.className = 'js';

  function say(text) { note.textContent = text; note.hidden = !text; }
  function label() {
    var on = wanted && !ended;
    play.textContent = on ? 'Pause' : 'Play';
    play.setAttribute('aria-pressed', on ? 'true' : 'false');
  }
  function start() {
    // A live stream: after a pause, join it where it is now rather than play what was buffered then.
    if (!audio.currentSrc || audio.error || (quietSince && Date.now() - quietSince > 3000)) {
      audio.src = variant + '.mp3' + query;
      audio.load();
    }
    quietSince = 0;
    var going = audio.play();
    if (going && going.catch) { going.catch(function () { if (!audio.error) { wanted = false; label(); } }); }
  }
  play.addEventListener('click', function () {
    if (ended) { return; }
    wanted = !wanted;
    clearTimeout(retry);
    if (wanted) { say(''); start(); } else { audio.pause(); quietSince = Date.now(); }
    label();
  });
  audio.addEventListener('playing', function () { say(''); });
  audio.addEventListener('pause', function () { if (wanted && !quietSince) { quietSince = Date.now(); } });
  audio.addEventListener('error', function () {
    if (!wanted || ended) { return; }
    say('Reconnecting…');
    clearTimeout(retry);
    retry = setTimeout(function () { if (wanted && !ended) { start(); } }, 3000);
  });

  // The level: where the browser lets a page set it (a phone's own buttons work everywhere).
  try {
    audio.volume = 0.5;
    if (audio.volume === 0.5) {
      audio.volume = 1;
      level.hidden = false;
      level.addEventListener('input', function () { audio.volume = level.value / 100; });
    }
  } catch (error) { /* the level stays the phone's */ }

  var links = document.querySelectorAll('.choice a');
  Array.prototype.forEach.call(links, function (link) {
    link.addEventListener('click', function (event) {
      event.preventDefault();
      variant = link.getAttribute('data-variant');
      Array.prototype.forEach.call(links, function (other) { other.removeAttribute('aria-current'); });
      link.setAttribute('aria-current', 'true');
      if (wanted) { audio.removeAttribute('src'); audio.load(); start(); } else { audio.removeAttribute('src'); }
    });
  });

  function show(state) {
    byId('title').textContent = state.title || state.station || '';
    byId('artist').textContent = state.artist || '';
    byId('artist').hidden = !state.artist;
    byId('station').textContent = state.station || '';
    byId('station').hidden = !state.title;      // without a track the heading is the station already
    byId('count').textContent = String(state.listeners);
    if ('mediaSession' in navigator && window.MediaMetadata) {
      var picture = document.querySelector('.still img');
      navigator.mediaSession.metadata = new MediaMetadata({
        title: state.title || state.station || '', artist: state.artist || '', album: state.room || state.station || '',
        artwork: picture ? [{src: picture.src}] : []
      });
    }
  }
  function over() {
    ended = true;
    wanted = false;
    audio.pause();
    play.disabled = true;
    label();
    say('This link has ended. Ask for a new one on the desktop.');
  }
  function follow() {
    if (ended || document.hidden) { return; }
    fetch('state.json' + query, {cache: 'no-store', credentials: 'omit', referrerPolicy: 'no-referrer'})
      .then(function (answer) {
        if (answer.status === 401 || answer.status === 403 || answer.status === 404) { over(); return null; }
        return answer.ok ? answer.json() : null;
      })
      .then(function (state) { if (state) { show(state); } })
      .catch(function () { /* the next round asks again */ });
  }
  setInterval(follow, 5000);
  document.addEventListener('visibilitychange', follow);
  label();
})();
'''


def render(status, room, has_still, token, variant, nonce):
    """The page for one station as `status` (Stream.status()) has it. `token` is the listener token that asked."""
    variant = variant if variant in VARIANTS else 'full'
    value = state(status, room)
    text = lambda words: html.escape(str(words), quote=True)
    query = '?token=' + urllib.parse.quote(token, safe='')
    address = lambda name, extra='': text(name + query + extra)
    heading = value['title'] or value['station']
    still = '<img src="%s" alt="%s">' % (address(PICTURE), text(value['room'] or value['station'])) if has_still else ''
    choice = ''.join(
        '<a href="%s" data-variant="%s" data-stream="%s"%s>%s</a>' % (
            address('', '' if name == 'full' else '&stream=' + name), name, address(name + '.mp3'),
            ' aria-current="true"' if name == variant else '', text(words))
        for name, words in VARIANTS.items())
    return '''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="referrer" content="no-referrer">
<meta name="theme-color" content="#12141a">
<title>%(tab)s</title>
<style nonce="%(nonce)s">%(style)s</style>
</head>
<body>
<figure class="still">%(still)s</figure>
<main>
<p class="room"%(no_room)s>%(room)s</p>
<h1 id="title">%(heading)s</h1>
<p class="artist" id="artist"%(no_artist)s>%(artist)s</p>
<p class="station" id="station"%(no_station)s>%(station)s</p>
<audio id="player" controls preload="none" data-variant="%(variant)s" src="%(stream)s"></audio>
<div class="controls">
<button id="play" type="button" aria-pressed="false">Play</button>
<input id="level" type="range" min="0" max="100" value="100" aria-label="Level" hidden>
</div>
<p class="note" id="note" role="status" hidden></p>
<nav class="choice" aria-label="What you hear">%(choice)s</nav>
<p class="foot"><span id="count">%(listeners)d</span> listening</p>
</main>
<script nonce="%(nonce)s">%(script)s</script>
</body>
</html>
''' % {'tab': text('%s · Listening Room' % (value['room'] or value['station'] or 'Station')), 'nonce': text(nonce),
       'style': STYLE, 'script': SCRIPT, 'still': still, 'room': text(value['room']),
       'no_room': '' if value['room'] else ' hidden', 'heading': text(heading), 'artist': text(value['artist']),
       'no_artist': '' if value['artist'] else ' hidden', 'no_station': '' if value['title'] else ' hidden',
       'station': text(value['station']), 'variant': variant,
       'stream': address(variant + '.mp3'), 'choice': choice, 'listeners': value['listeners']}
