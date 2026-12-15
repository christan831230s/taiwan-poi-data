# Taiwan everyday places (OpenStreetMap)

A compact list of stations, bus stops, supermarkets and convenience stores, gyms, parks, bars, cafés, hospitals and
clinics in Taiwan, extracted from [OpenStreetMap](https://www.openstreetmap.org/) and rebuilt about every 4 weeks.

台灣的車站、公車站、超市／超商、健身房、公園、酒吧、咖啡店、醫院／診所清單，取自 OpenStreetMap，約每 4 週自動更新一次。

- **Data**: [`data/poi-tw.tsv.gz`](data/poi-tw.tsv.gz). The format is described at the top of [`build_poi.py`](build_poi.py).
- **Updates**: the [workflow](.github/workflows/update.yml) checks every Monday. To update at once: *Actions → Update place list → Run workflow*, with *force* ticked.
- **Source**: the Taiwan extract by [Geofabrik](https://download.geofabrik.de/asia/taiwan.html), or the one by
  [kcwu's OpenStreetMap site](https://osm.kcwu.csie.org/) when Geofabrik can't be reached. Thanks to both.

## Licence

The data is © OpenStreetMap contributors and available under the
[Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/). Anyone who uses it must credit
OpenStreetMap: see <https://www.openstreetmap.org/copyright>.
