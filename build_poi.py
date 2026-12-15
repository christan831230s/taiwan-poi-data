"""
Build a compact list of everyday places in Taiwan from an OpenStreetMap extract.

    python build_poi.py --download                 # fetch the latest Taiwan extract, then build
    python build_poi.py --download --if-older 25   # only when the list is 25 days old or more (the weekly workflow)
    python build_poi.py                            # build from cache/taiwan-latest.osm.pbf
    python build_poi.py --force                    # build even when nothing changed, and skip the category check

Needs:  python -m pip install osmium zstandard

The extract comes from Geofabrik. When Geofabrik can't be reached (it is sometimes overloaded), the daily extract of
kcwu's OpenStreetMap site is used instead: https://osm.kcwu.csie.org/download/tw-extract/README.txt

Writes data/poi-tw.tsv.gz. Categories and their tags:
  metro    railway=station (node, way or relation), with its kind: metro | rail (TRA) | hsr
  bus      highway=bus_stop (nodes)
  grocery  shop=supermarket|convenience
  gym      leisure=fitness_centre|sports_centre
  park     leisure=park, named
  bar      amenity=bar|pub|biergarten
  cafe     amenity=cafe
  health   amenity=hospital|clinic
Ways and relations are placed at the centre of their bounding box.

File format (UTF-8, gzip): a header line "#rb-poi<TAB>1<TAB><data date><TAB><rows>", then one place per line:
  cat <TAB> kind <TAB> lat*1e5 <TAB> lng*1e5 <TAB> names as JSON {"": local name, "en": ..., "ja": ..., ...}
Map data (c) OpenStreetMap contributors, ODbL.
"""

import argparse
import email.utils
import gzip
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

import osmium

ROOT = os.path.dirname(os.path.abspath(__file__))
PBF = os.path.join(ROOT, 'cache', 'taiwan-latest.osm.pbf')
OUT = os.path.join(ROOT, 'data', 'poi-tw.tsv.gz')
URL = 'https://download.geofabrik.de/asia/taiwan-latest.osm.pbf'
BACKUP_URL = 'https://osm.kcwu.csie.org/download/tw-extract/recent/taiwan-latest.o5m.zst'
FORMAT = 1
CATS = ('metro', 'bus', 'grocery', 'gym', 'park', 'bar', 'cafe', 'health')
RETRY_WAITS = (60, 300)  # seconds before each new attempt at the same server
TIMEOUT = 120
MAX_DROP = 0.3  # a category losing more than this between two builds means something broke upstream

# '' is the local name, then one per language.
NAME_TAGS = (('', 'name'), ('en', 'name:en'), ('ja', 'name:ja'), ('fr', 'name:fr'), ('de', 'name:de'), ('zh', 'name:zh-Hant'))
KEYS = ('railway', 'highway', 'shop', 'leisure', 'amenity')

# Taiwan, Penghu, Kinmen and Matsu.
BOX = (21.5, 26.5, 118.0, 122.5)


def category(t):
    """The category of an object from its tags, or ''. Parks need a name."""
    am = t.get('amenity', '')
    if t.get('railway') == 'station':
        return 'metro'
    if t.get('highway') == 'bus_stop':
        return 'bus'
    if t.get('shop') in ('supermarket', 'convenience'):
        return 'grocery'
    if t.get('leisure') in ('fitness_centre', 'sports_centre'):
        return 'gym'
    if t.get('leisure') == 'park':
        return 'park' if t.get('name') else ''
    if am in ('bar', 'pub', 'biergarten'):
        return 'bar'
    if am == 'cafe':
        return 'cafe'
    if am in ('hospital', 'clinic'):
        return 'health'
    return ''


def kind(t):
    """metro (MRT, light rail), hsr, or rail (TRA and anything else)."""
    station = t.get('station', '')
    text = ' '.join((t.get('network', ''), t.get('operator', ''), t.get('name', '')))
    if station in ('subway', 'light_rail', 'monorail') or re.search(r'捷運|輕軌|Metro|MRT', text):
        return 'metro'
    if re.search(r'高鐵|高速鐵路|High Speed', text):
        return 'hsr'
    return 'rail'


def names(t):
    n = {}
    for k, tag in NAME_TAGS:
        v = (t.get(tag) or '').strip()
        if v and (k == '' or v != n.get('', '')):
            n[k] = v[:80]
    if '' not in n and t.get('brand'):
        n[''] = t['brand'].strip()[:80]
    return n


class Collector(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.rows = {}
        self.skipped = 0

    def add(self, key, tags, lat, lng):
        if not (BOX[0] <= lat <= BOX[1] and BOX[2] <= lng <= BOX[3]):
            return
        cat = category(tags)
        if not cat:
            return
        k = kind(tags) if cat == 'metro' else ''
        self.rows[key] = (cat, k, round(lat * 1e5), round(lng * 1e5), names(tags))

    @staticmethod
    def wanted(tags):
        return any(k in tags for k in KEYS)

    def node(self, n):
        if not self.wanted(n.tags) or not n.location.valid():
            return
        self.add(('n', n.id), dict(n.tags), n.location.lat, n.location.lon)

    def way(self, w):
        tags = w.tags
        if not self.wanted(tags) or tags.get('highway') == 'bus_stop':
            return
        t = dict(tags)
        if not category(t):
            return
        box = self.bbox(nd.location for nd in w.nodes)
        if box:
            self.add(('w', w.id), t, *box)

    def area(self, a):
        # Closed ways are handled in way(); only multipolygon relations are new here.
        if a.from_way() or not self.wanted(a.tags):
            return
        t = dict(a.tags)
        if not category(t) or t.get('highway') == 'bus_stop':
            return
        box = self.bbox(nd.location for ring in a.outer_rings() for nd in ring)
        if box:
            self.add(('r', a.orig_id()), t, *box)

    def bbox(self, locations):
        la1 = lo1 = 999.0
        la2 = lo2 = -999.0
        seen = False
        try:
            for loc in locations:
                if not loc.valid():
                    continue
                seen = True
                la1, la2 = min(la1, loc.lat), max(la2, loc.lat)
                lo1, lo2 = min(lo1, loc.lon), max(lo2, loc.lon)
        except osmium.InvalidLocationError:
            pass
        if not seen:
            self.skipped += 1  # cut off at the edge of the extract
            return None
        return (la1 + la2) / 2, (lo1 + lo2) / 2


def fetch(url, path):
    """One attempt at a file: nothing is replaced until the whole file is here."""
    req = urllib.request.Request(url, headers={'User-Agent': 'taiwan-poi-build/1.0'})
    if os.path.exists(path):
        req.add_header('If-Modified-Since', email.utils.formatdate(os.path.getmtime(path), usegmt=True))
    tmp = path + '.part'
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            size = int(r.headers.get('Content-Length') or 0)
            print(f'Downloading {r.url} ({size / 1e6:.0f} MB)...', flush=True)
            with open(tmp, 'wb') as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
        got = os.path.getsize(tmp)
        if size and got != size:
            raise ConnectionError(f'download cut short ({got / 1e6:.0f} of {size / 1e6:.0f} MB)')
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def fetch_patiently(url, path):
    """Whether the file is here and current, after a few attempts."""
    for wait in RETRY_WAITS + (None,):
        try:
            fetch(url, path)
            return True
        except urllib.error.HTTPError as e:
            if e.code == 304:
                print('The cached extract is the latest one.')
                return True
            error = e
            if e.code < 500:
                wait = None  # refused or gone: asking again won't help
        except (OSError, http.client.HTTPException) as e:  # timeouts, dropped connections, cut-off downloads
            error = e
        print(f'{url}: {error}.' + (f' Trying again in {wait} s.' if wait else ' Giving up on this server.'), flush=True)
        if not wait:
            return False
        time.sleep(wait)


def download(path):
    """Fetch the latest extract, from Geofabrik or else the backup; returns the file to build from."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if fetch_patiently(URL, path):
        return path
    packed = os.path.join(os.path.dirname(path), 'taiwan-latest.o5m.zst')
    if not fetch_patiently(BACKUP_URL, packed):
        sys.exit('No extract could be downloaded, the old list is kept.')
    import zstandard
    unpacked = packed[:-len('.zst')]
    with open(packed, 'rb') as src, open(unpacked, 'wb') as dst:
        zstandard.ZstdDecompressor().copy_stream(src, dst)
    return unpacked


def data_date(path):
    """The extract's date from its header, else the file's date."""
    try:
        reader = osmium.io.Reader(path, osmium.osm.osm_entity_bits.NOTHING)
        head = reader.header()
        stamp = head.get('osmosis_replication_timestamp', '') or head.get('timestamp', '')
        reader.close()
        if stamp:
            return stamp[:10]
    except Exception:  # noqa: BLE001 - the date is only a label
        pass
    return time.strftime('%Y-%m-%d', time.gmtime(os.path.getmtime(path)))


def output_date(path):
    """The data date in an existing output file's header, or ''."""
    try:
        with gzip.open(path, 'rt', encoding='utf-8') as f:
            head = f.readline().rstrip('\n').split('\t')
        return head[2] if len(head) == 4 and head[0] == '#rb-poi' and head[1] == str(FORMAT) else ''
    except OSError:
        return ''


def output_counts(path):
    """Places per category in an existing output file; {} without one."""
    counts = {}
    try:
        with gzip.open(path, 'rt', encoding='utf-8') as f:
            next(f, None)
            for line in f:
                cat = line.split('\t', 1)[0]
                counts[cat] = counts.get(cat, 0) + 1
    except (OSError, EOFError):
        return {}
    return counts


def main():
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument('--download', action='store_true', help='fetch the latest Taiwan extract first')
    ap.add_argument('--pbf', default=PBF, help='OpenStreetMap extract (.osm.pbf)')
    ap.add_argument('--out', default=OUT, help='output file (.tsv.gz)')
    ap.add_argument('--force', action='store_true', help='build even when the output is already from this extract')
    ap.add_argument('--if-older', type=int, metavar='DAYS',
                    help='do nothing (no download either) while the output holds data younger than DAYS days')
    args = ap.parse_args()

    have = output_date(args.out)
    if args.if_older and have and not args.force:
        age = (time.time() - time.mktime(time.strptime(have, '%Y-%m-%d'))) / 86400
        if age < args.if_older:
            print(f'The place list holds OSM data of {have} ({age:.0f} days old): next update after {args.if_older} days.')
            return

    if args.download:
        args.pbf = download(args.pbf)
    if not os.path.exists(args.pbf):
        sys.exit(f'No extract at {args.pbf}: run with --download, or pass --pbf.')
    date = data_date(args.pbf)
    if not args.force and output_date(args.out) == date:
        print(f'{args.out} already holds the OSM data of {date}: nothing to build.')
        return

    started = time.time()
    h = Collector()
    h.apply_file(args.pbf, locations=True, idx='flex_mem')
    rows = sorted(h.rows.values(), key=lambda r: (r[0], r[2], r[3]))
    if len(rows) < 10000:
        sys.exit(f'Only {len(rows)} places found: the extract looks broken, the old list is kept.')

    counts = {}
    for r in rows:
        counts[r[0]] = counts.get(r[0], 0) + 1
    before = {} if args.force else output_counts(args.out)
    lost = [f'{c} {before[c]} -> {counts.get(c, 0)}' for c in CATS if before.get(c) and counts.get(c, 0) < before[c] * (1 - MAX_DROP)]
    if lost:
        sys.exit('Too many places disappeared, the old list is kept (--force to accept): ' + ', '.join(lost))

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    tmp = args.out + '.part'
    with gzip.open(tmp, 'wt', encoding='utf-8', newline='\n', compresslevel=9) as f:
        f.write(f'#rb-poi\t{FORMAT}\t{date}\t{len(rows)}\n')
        for cat, k, la, lo, n in rows:
            f.write(f'{cat}\t{k}\t{la}\t{lo}\t{json.dumps(n, ensure_ascii=False, separators=(",", ":"))}\n')
    os.replace(tmp, args.out)

    print(f'OSM data of {date}: {len(rows)} places in {time.time() - started:.0f} s '
          f'({h.skipped} shapes cut off at the edge skipped)')
    for cat in CATS:
        print(f'  {cat:8} {counts.get(cat, 0):7}')
    print(f'Wrote {args.out} ({os.path.getsize(args.out) / 1e6:.1f} MB)')


if __name__ == '__main__':
    main()
