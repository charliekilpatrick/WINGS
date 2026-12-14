"""Daily Transient Name Server catalog for the mosaic viewer.

The staged public-object CSV is every transient reported to TNS. Objects
from before TNS (historic supernovae such as SN 2006mq) are a separate
search export. The cron job keeps both in one sqlite cache.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import math
import os
import re
import sqlite3
import time
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .sky import pix_to_world, world_to_pix

log = logging.getLogger(__name__)

TNS_CSV_URL = (
    'https://www.wis-tns.org/sites/default/files/tns_public_objects/'
    'tns_public_objects.csv.zip'
)
TNS_HISTORIC_URL = (
    'https://www.wis-tns.org/search?isTNS_AT=no&format=csv&num_page={size}&page={page}'
)
_HISTORIC_PAGE_SIZE = 100
_HISTORIC_MAX_PAGES = 400
_HISTORIC_PAUSE_SEC = 0.8
_DEFAULT_CACHE = Path('/data/ckilpatrick/WINGS/var/tns')
_GUEST_NAME = os.environ.get('TNS_GUEST_NAME', 'ckilpatrick WINGS')
_PAD_ARCSEC = 5.0
_QUERY_CAP = 400

_COLUMNS = (
    'objid',
    'name_prefix',
    'name',
    'ra',
    'declination',
    'redshift',
    'type',
    'reporting_group',
    'source_group',
    'discoverydate',
    'discoverymag',
    'filter',
    'reporters',
    'internal_names',
    'discovery_bibcode',
    'class_bibcodes',
    'lastmodified',
    'host',
)


def cache_dir() -> Path:
    override = os.environ.get('TNS_CACHE_DIR')
    return Path(override) if override else _DEFAULT_CACHE


def catalog_db_path() -> Path:
    return cache_dir() / 'tns_public.sqlite'


def historic_csv_path() -> Path:
    return cache_dir() / 'tns_historic.csv'


def _user_agent() -> str:
    name = _GUEST_NAME.replace('"', '')
    return f'tns_marker{{"tns_id":0,"type":"guest","name":"{name}"}}'


def _blank(value: str | None) -> str:
    text = (value or '').strip()
    if text.lower() in {'null', 'none', 'nan'}:
        return ''
    return text


def _float_or_none(value: str | None) -> float | None:
    text = _blank(value)
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def _normalize_ra(ra: float) -> float:
    return ra % 360.0


def _split_ra_range(lo: float, hi: float) -> list[tuple[float, float]]:
    """RA interval that may cross 0h. ``hi - lo`` is the unwrapped span."""
    if hi - lo >= 360.0:
        return [(0.0, 360.0)]
    lo_n = lo % 360.0
    hi_n = hi % 360.0
    if lo_n <= hi_n:
        return [(lo_n, hi_n)]
    return [(lo_n, 360.0), (0.0, hi_n)]


def ra_intervals(ras: Iterable[float], pad_deg: float) -> list[tuple[float, float]]:
    """Smallest RA intervals covering ``ras``, padded, split at 0h."""
    values = sorted(_normalize_ra(float(ra)) for ra in ras)
    if not values:
        return []
    if len(values) == 1 or values[-1] - values[0] <= 180.0:
        return _split_ra_range(values[0] - pad_deg, values[-1] + pad_deg)
    gaps = [(values[i + 1] - values[i], i) for i in range(len(values) - 1)]
    gaps.append((values[0] + 360.0 - values[-1], -1))
    _width, index = max(gaps)
    if index < 0:
        return _split_ra_range(values[0] - pad_deg, values[-1] + pad_deg)
    start = values[index + 1]
    end = values[index]
    return _split_ra_range(start - pad_deg, end + 360.0 + pad_deg)


def _open_catalog_text(source: Path) -> tuple[str | None, io.TextIOBase, list[Any]]:
    """Return ``(built_at, csv text positioned at the first data row, closers)``."""
    closers: list[Any] = []
    if zipfile.is_zipfile(source):
        archive = zipfile.ZipFile(source)
        closers.append(archive)
        names = [name for name in archive.namelist() if name.lower().endswith('.csv')]
        if not names:
            raise ValueError(f'No CSV member in {source}')
        raw = archive.open(names[0])
        closers.append(raw)
        text: io.TextIOBase = io.TextIOWrapper(raw, encoding='utf-8', newline='')
        closers.append(text)
    else:
        text = source.open(encoding='utf-8', newline='')
        closers.append(text)
    first = text.readline()
    if not first:
        raise ValueError(f'Empty TNS catalog: {source}')
    built_at = None
    header_line = first
    if 'objid' not in first.lower():
        built_at = first.strip().strip('"')
        header_line = text.readline()
    if 'objid' not in header_line.lower():
        raise ValueError(f'TNS catalog is missing its header: {source}')
    # DictReader consumes the remaining rows. The header was already read.
    fieldnames = [name.strip() for name in next(csv.reader([header_line]))]
    reader = csv.DictReader(text, fieldnames=fieldnames)
    return built_at, reader, closers  # type: ignore[return-value]


def _row_to_record(row: dict[str, str | None]) -> tuple[Any, ...] | None:
    ra = _float_or_none(row.get('ra'))
    dec = _float_or_none(row.get('declination'))
    objid = _blank(row.get('objid'))
    name = _blank(row.get('name'))
    if ra is None or dec is None or not objid or not name:
        return None
    if not -90.0 <= dec <= 90.0:
        return None
    return (
        objid,
        _blank(row.get('name_prefix')),
        name,
        _normalize_ra(ra),
        dec,
        _float_or_none(row.get('redshift')),
        _blank(row.get('type')),
        _blank(row.get('reporting_group')),
        _blank(row.get('source_group')),
        _blank(row.get('discoverydate')),
        _float_or_none(row.get('discoverymag')),
        _blank(row.get('filter')),
        _blank(row.get('reporters')),
        _blank(row.get('internal_names')),
        _blank(row.get('Discovery_ADS_bibcode')),
        _blank(row.get('Class_ADS_bibcodes')),
        _blank(row.get('lastmodified')),
        _blank(row.get('host')),
    )


def _sexagesimal_degrees(value: str | None, *, hours: bool) -> float | None:
    text = _blank(value)
    if not text:
        return None
    if ':' not in text:
        number = _float_or_none(text)
        return None if number is None else (number * 15.0 if hours else number)
    sign = -1.0 if text.startswith('-') else 1.0
    parts = text.lstrip('+-').split(':')
    try:
        nums = [float(part) for part in parts[:3]]
    except ValueError:
        return None
    while len(nums) < 3:
        nums.append(0.0)
    angle = nums[0] + nums[1] / 60.0 + nums[2] / 3600.0
    if hours:
        angle *= 15.0
    return sign * angle


def _split_display_name(raw: str | None) -> tuple[str, str]:
    text = _blank(raw)
    parts = text.split()
    if len(parts) >= 2 and parts[0].upper() in {'SN', 'AT', 'FRB', 'TDE'}:
        return parts[0].upper(), ''.join(parts[1:])
    return '', text


def _discoverer(remarks: str | None) -> str:
    match = re.search(r'Discoverer=([^;\]]+)', remarks or '')
    return match.group(1).strip() if match else ''


def _historic_record(row: dict[str, str | None]) -> tuple[Any, ...] | None:
    prefix, name = _split_display_name(row.get('Name'))
    ra = _sexagesimal_degrees(row.get('RA'), hours=True)
    dec = _sexagesimal_degrees(row.get('DEC'), hours=False)
    objid = _blank(row.get('ID'))
    if ra is None or dec is None or not objid or not name:
        return None
    if not -90.0 <= dec <= 90.0:
        return None
    reporters = _blank(row.get('Sender')) or _discoverer(row.get('Remarks'))
    return (
        objid,
        prefix,
        name,
        _normalize_ra(ra),
        dec,
        _float_or_none(row.get('Redshift')),
        _blank(row.get('Obj. Type')),
        _blank(row.get('Reporting Group/s')),
        _blank(row.get('Discovery Data Source/s')),
        _blank(row.get('Discovery Date (UT)')),
        _float_or_none(row.get('Discovery Mag/Flux')),
        _blank(row.get('Discovery Filter')),
        reporters,
        _blank(row.get('Disc. Internal Name')),
        _blank(row.get('Discovery Bibcode')),
        _blank(row.get('Classification Bibcodes')),
        '',
        _blank(row.get('Host Name')),
    )


def _merge_historic_csv(conn: sqlite3.Connection, path: Path, insert: str) -> int:
    """Add pre-TNS supernovae that are not already in the public catalog."""
    known_names = {row[0] for row in conn.execute('SELECT name FROM objects')}
    known_ids = {row[0] for row in conn.execute('SELECT objid FROM objects')}
    added = 0
    batch: list[tuple[Any, ...]] = []
    with path.open(encoding='utf-8', newline='') as handle:
        for row in csv.DictReader(handle):
            record = _historic_record(row)
            if record is None or record[2] in known_names:
                continue
            objid = record[0]
            if objid in known_ids:
                objid = f'H{objid}'
                record = (objid, *record[1:])
            known_names.add(record[2])
            known_ids.add(objid)
            batch.append(record)
            added += 1
            if len(batch) >= 5000:
                conn.executemany(insert, batch)
                batch.clear()
    if batch:
        conn.executemany(insert, batch)
    return added


def _bot_marker() -> str | None:
    bot_id = (os.environ.get('TNS_BOT_ID') or '').strip()
    bot_name = (os.environ.get('TNS_BOT_NAME') or '').strip().replace('"', '')
    api_key = (os.environ.get('TNS_API_KEY') or '').strip()
    if not bot_id or not bot_name or not api_key:
        return None
    return f'tns_marker{{"tns_id":{bot_id},"type":"bot","name":"{bot_name}"}}'


def _fetch_historic_page(page: int) -> str:
    marker = _bot_marker()
    if marker is None:
        raise RuntimeError(
            'TNS_API_KEY, TNS_BOT_ID, and TNS_BOT_NAME are required to download historic supernovae'
        )
    url = TNS_HISTORIC_URL.format(size=_HISTORIC_PAGE_SIZE, page=page)
    body = urllib.parse.urlencode({'api_key': os.environ['TNS_API_KEY']}).encode()
    request = urllib.request.Request(url, data=body, headers={'User-Agent': marker})
    with urllib.request.urlopen(request, timeout=120) as response:
        text = response.read().decode('utf-8', 'replace')
    if not text.lstrip().startswith('"ID"') and not text.lstrip().startswith('ID'):
        raise RuntimeError(f'TNS historic catalog page {page} was not a CSV')
    return text


def download_historic_catalog(dest: Path) -> dict[str, Any]:
    """Page through the pre-TNS supernova search and write one CSV."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix('.csv.partial')
    n_rows = 0
    try:
        with tmp.open('w', encoding='utf-8', newline='') as handle:
            writer = None
            for page in range(_HISTORIC_MAX_PAGES):
                if page:
                    time.sleep(_HISTORIC_PAUSE_SEC)
                reader = csv.DictReader(io.StringIO(_fetch_historic_page(page)))
                if writer is None:
                    writer = csv.DictWriter(
                        handle,
                        fieldnames=list(reader.fieldnames or []),
                        extrasaction='ignore',
                    )
                    writer.writeheader()
                rows = list(reader)
                for row in rows:
                    writer.writerow(row)
                n_rows += len(rows)
                log.info('TNS historic page %s: %s rows', page, len(rows))
                if len(rows) < _HISTORIC_PAGE_SIZE:
                    break
            else:
                raise RuntimeError('TNS historic catalog exceeded the page cap')
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise
    os.replace(tmp, dest)
    return {'n_rows': n_rows, 'path': str(dest)}


def ensure_historic_catalog(*, max_age_days: float | None = None) -> Path | None:
    """Return the cached historic CSV, refreshing it when it is missing or old."""
    path = historic_csv_path()
    if max_age_days is None:
        try:
            max_age_days = float(os.environ.get('TNS_HISTORIC_MAX_AGE_DAYS', '7'))
        except ValueError:
            max_age_days = 7.0
    if path.is_file():
        age_days = (time.time() - path.stat().st_mtime) / 86400.0
        if age_days < max_age_days:
            return path
    if _bot_marker() is None:
        log.warning('Historic supernova download skipped; TNS bot credentials are unset')
        return path if path.is_file() else None
    try:
        download_historic_catalog(path)
    except Exception as exc:
        log.warning('Historic supernova download failed: %s', exc)
        return path if path.is_file() else None
    return path


def build_sqlite(
    source: Path,
    db_path: Path,
    *,
    built_at: str | None = None,
    historic_csv: Path | None = None,
) -> dict[str, Any]:
    """Load a TNS CSV or zip into ``db_path`` and replace any previous file."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = db_path.with_suffix('.sqlite.building')
    if tmp.exists():
        tmp.unlink()
    stamp, reader, closers = _open_catalog_text(source)
    built = built_at or stamp or ''
    n_rows = 0
    n_kept = 0
    n_historic = 0
    try:
        conn = sqlite3.connect(tmp)
        try:
            conn.execute('PRAGMA journal_mode=OFF')
            conn.execute('PRAGMA synchronous=OFF')
            conn.execute(
                '''
                CREATE TABLE objects (
                    objid TEXT PRIMARY KEY,
                    name_prefix TEXT,
                    name TEXT,
                    ra REAL NOT NULL,
                    declination REAL NOT NULL,
                    redshift REAL,
                    type TEXT,
                    reporting_group TEXT,
                    source_group TEXT,
                    discoverydate TEXT,
                    discoverymag REAL,
                    filter TEXT,
                    reporters TEXT,
                    internal_names TEXT,
                    discovery_bibcode TEXT,
                    class_bibcodes TEXT,
                    lastmodified TEXT,
                    host TEXT
                )
                '''
            )
            conn.execute('CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)')
            batch: list[tuple[Any, ...]] = []
            placeholders = ','.join('?' for _ in _COLUMNS)
            insert = f'INSERT OR REPLACE INTO objects ({",".join(_COLUMNS)}) VALUES ({placeholders})'
            for row in reader:  # type: ignore[union-attr]
                n_rows += 1
                record = _row_to_record(row)
                if record is None:
                    continue
                batch.append(record)
                n_kept += 1
                if len(batch) >= 5000:
                    conn.executemany(insert, batch)
                    batch.clear()
            if batch:
                conn.executemany(insert, batch)
            n_historic = 0
            if historic_csv is not None and Path(historic_csv).is_file():
                n_historic = _merge_historic_csv(conn, Path(historic_csv), insert)
                n_kept += n_historic
            conn.execute('CREATE INDEX idx_dec_ra ON objects(declination, ra)')
            conn.executemany(
                'INSERT INTO meta (key, value) VALUES (?, ?)',
                (
                    ('built_at', built),
                    ('n_objects', str(n_kept)),
                    ('n_historic', str(n_historic)),
                    ('source_rows', str(n_rows)),
                ),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise
    finally:
        for closer in reversed(closers):
            closer.close()
    try:
        os.replace(tmp, db_path)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise
    return {
        'built_at': built,
        'n_objects': n_kept,
        'n_historic': n_historic,
        'source_rows': n_rows,
        'path': str(db_path),
    }


def download_catalog(dest: Path) -> Path:
    """Download the full public-object zip. A failed download leaves ``dest`` unchanged."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix('.zip.partial')
    request = urllib.request.Request(TNS_CSV_URL, headers={'User-Agent': _user_agent()})
    try:
        with urllib.request.urlopen(request, timeout=180) as response, tmp.open('wb') as handle:
            while True:
                chunk = response.read(1024 * 256)
                if not chunk:
                    break
                handle.write(chunk)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise
    os.replace(tmp, dest)
    return dest


def update_public_catalog(*, zip_path: Path | None = None) -> dict[str, Any]:
    """Refresh the on-disk catalog from TNS, or from an already downloaded zip."""
    root = cache_dir()
    archive = Path(zip_path) if zip_path is not None else root / 'tns_public_objects.csv.zip'
    if zip_path is None:
        download_catalog(archive)
    historic = ensure_historic_catalog()
    meta = build_sqlite(archive, catalog_db_path(), historic_csv=historic)
    meta['downloaded_at'] = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    (root / 'tns_public.json').write_text(json.dumps(meta, indent=2) + '\n')
    return meta


def _read_meta(conn: sqlite3.Connection) -> dict[str, str]:
    try:
        rows = conn.execute('SELECT key, value FROM meta').fetchall()
    except sqlite3.Error:
        return {}
    return {str(key): '' if value is None else str(value) for key, value in rows}


def _sky_query(wcs: dict[str, Any]) -> dict[str, Any] | None:
    try:
        nx = float(wcs.get('nx') or 0)
        ny = float(wcs.get('ny') or 0)
    except (TypeError, ValueError):
        return None
    if nx < 1 or ny < 1:
        return None
    corners: list[tuple[float, float]] = []
    samples = (
        (0.5, 0.5),
        (nx + 0.5, 0.5),
        (0.5, ny + 0.5),
        (nx + 0.5, ny + 0.5),
        ((nx + 1.0) / 2.0, 0.5),
        ((nx + 1.0) / 2.0, ny + 0.5),
        (0.5, (ny + 1.0) / 2.0),
        (nx + 0.5, (ny + 1.0) / 2.0),
    )
    for x, y in samples:
        sky = pix_to_world(x, y, wcs)
        if sky is not None:
            corners.append(sky)
    if len(corners) < 3:
        return None
    decs = [dec for _ra, dec in corners]
    dec_pad = _PAD_ARCSEC / 3600.0
    dec_min = max(-90.0, min(decs) - dec_pad)
    dec_max = min(90.0, max(decs) + dec_pad)
    mid_dec = (dec_min + dec_max) / 2.0
    cos_dec = max(0.05, math.cos(math.radians(mid_dec)))
    ra_pad = min(1.0, (_PAD_ARCSEC / 3600.0) / cos_dec)
    return {
        'nx': nx,
        'ny': ny,
        'dec_min': dec_min,
        'dec_max': dec_max,
        'intervals': ra_intervals((ra for ra, _dec in corners), ra_pad),
    }


def _public_record(row: sqlite3.Row, x: float, y: float) -> dict[str, Any]:
    prefix = row['name_prefix'] or ''
    name = row['name'] or ''
    display = f'{prefix} {name}'.strip()
    classification = row['type'] or ''
    return {
        'objid': row['objid'],
        'name': display,
        'name_prefix': prefix,
        'tns_name': name,
        'ra': row['ra'],
        'dec': row['declination'],
        'x': x,
        'y': y,
        'type': classification,
        'classification': classification or 'Unclassified',
        'redshift': row['redshift'],
        'discoverydate': row['discoverydate'] or '',
        'discoverymag': row['discoverymag'],
        'filter': row['filter'] or '',
        'reporting_group': row['reporting_group'] or '',
        'source_group': row['source_group'] or '',
        'reporters': row['reporters'] or '',
        'internal_names': row['internal_names'] or '',
        'host': row['host'] or '',
        'discovery_bibcode': row['discovery_bibcode'] or '',
        'class_bibcodes': row['class_bibcodes'] or '',
        'lastmodified': row['lastmodified'] or '',
        'url': f'https://www.wis-tns.org/object/{name}',
    }


def _empty(message: str, *, available: bool = False) -> dict[str, Any]:
    return {
        'available': available,
        'built_at': '',
        'n_on_image': 0,
        'truncated': False,
        'message': message,
        'objects': [],
    }


def transients_on_image(
    wcs: dict[str, Any] | None,
    *,
    db_path: Path | None = None,
    limit: int = _QUERY_CAP,
) -> dict[str, Any]:
    """TNS objects whose coordinates fall on the displayed mosaic."""
    if not wcs:
        return _empty('Mosaic has no WCS.')
    path = Path(db_path) if db_path is not None else catalog_db_path()
    if not path.is_file():
        return _empty('TNS catalog has not been downloaded yet.')
    box = _sky_query(wcs)
    if box is None:
        return _empty('Mosaic WCS does not cover a sky footprint.')
    sql = (
        'SELECT objid, name_prefix, name, ra, declination, redshift, type, '
        'reporting_group, source_group, discoverydate, discoverymag, filter, '
        'reporters, internal_names, discovery_bibcode, class_bibcodes, lastmodified, host '
        'FROM objects WHERE declination BETWEEN ? AND ? AND ra >= ? AND ra <= ?'
    )
    try:
        conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    except sqlite3.Error as exc:
        log.warning('TNS catalog unreadable: %s', exc)
        return _empty('TNS catalog could not be read.')
    try:
        conn.row_factory = sqlite3.Row
        meta = _read_meta(conn)
        found: list[dict[str, Any]] = []
        truncated = False
        nx = box['nx']
        ny = box['ny']
        for ra_lo, ra_hi in box['intervals']:
            try:
                cursor = conn.execute(sql, (box['dec_min'], box['dec_max'], ra_lo, ra_hi))
            except sqlite3.Error as exc:
                log.warning('TNS catalog query failed: %s', exc)
                return _empty('TNS catalog could not be read.')
            for row in cursor:
                pix = world_to_pix(float(row['ra']), float(row['declination']), wcs)
                if pix is None:
                    continue
                x, y = pix
                if not (0.5 <= x <= nx + 0.5 and 0.5 <= y <= ny + 0.5):
                    continue
                found.append(_public_record(row, x, y))
                if len(found) > limit:
                    truncated = True
                    found = found[:limit]
                    break
            if truncated:
                break
    finally:
        conn.close()
    found.sort(key=lambda item: (item.get('discoverydate') or '', item.get('name') or ''), reverse=True)
    built = meta.get('built_at') or ''
    if not found:
        message = 'No TNS transients on this mosaic'
    else:
        noun = 'transient' if len(found) == 1 else 'transients'
        message = f'{len(found)} TNS {noun} on this mosaic'
    if built:
        message += f' (catalog {built} UTC)'
    if truncated:
        message += f'; showing the first {limit}'
    return {
        'available': True,
        'built_at': built,
        'n_on_image': len(found),
        'truncated': truncated,
        'message': message,
        'objects': found,
    }
