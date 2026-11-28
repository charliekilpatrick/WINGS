"""Mosaic viewer / download compatibility with Rice CompImageHDU L3 coadds."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from astropy.io import fits
from django.test import SimpleTestCase, override_settings

from manager.st123.inventory import (
    discover_mosaic_images,
    has_mosaic_coadd,
    resolve_display_image,
)
from manager.st123.preview import build_preview
from manager.st123.sky import image_shape_from_header, read_image_header


def _write_coadd(
    path: Path,
    *,
    instrument: str,
    filt: str,
    compress: bool,
    ny: int = 96,
    nx: int = 128,
) -> Path:
    sci = np.full((ny, nx), 0.02, dtype=np.float32)
    sci[24:72, 32:96] = 1.8
    wht = np.zeros((ny, nx), dtype=np.float32)
    wht[24:72, 32:96] = 8.0
    ctx = np.zeros((ny, nx), dtype=np.int32)
    ctx[24:72, 32:96] = 1
    prim = fits.PrimaryHDU()
    prim.header['TELESCOP'] = 'HST'
    prim.header['INSTRUME'] = instrument
    prim.header['FILTER'] = filt
    prim.header['EXPTIME'] = 900.0
    if compress:
        prim.header['ST123CMP'] = True
    sci_hdr = fits.Header()
    for key, val in (
        ('CRVAL1', 33.1),
        ('CRVAL2', -5.2),
        ('CRPIX1', nx / 2.0),
        ('CRPIX2', ny / 2.0),
        ('CD1_1', -1.2e-5),
        ('CD1_2', 0.0),
        ('CD2_1', 0.0),
        ('CD2_2', 1.2e-5),
        ('CTYPE1', 'RA---TAN'),
        ('CTYPE2', 'DEC--TAN'),
        ('PHOTFLAM', 1.0e-19),
        ('PHOTPLAM', 5500.0 if filt.startswith('F5') else 8000.0),
        ('FILTER', filt),
        ('INSTRUME', instrument),
        ('DETECTOR', 'WFC' if instrument == 'ACS' else 'UVIS'),
    ):
        sci_hdr[key] = val
    hdus = [prim]
    if compress:
        for name, arr in (('SCI', sci), ('WHT', wht), ('CTX', ctx)):
            kwargs = {
                'data': arr,
                'name': name,
                'compression_type': 'RICE_1',
            }
            if name == 'SCI':
                kwargs['header'] = sci_hdr.copy()
            if np.issubdtype(arr.dtype, np.floating):
                kwargs['quantize_level'] = 16.0
            hdus.append(fits.CompImageHDU(**kwargs))
    else:
        hdus.extend(
            [
                fits.ImageHDU(sci, header=sci_hdr, name='SCI'),
                fits.ImageHDU(wht, name='WHT'),
                fits.ImageHDU(ctx, name='CTX'),
            ]
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    fits.HDUList(hdus).writeto(path, overwrite=True)
    return path


class CompressedL3MosaicTests(SimpleTestCase):
    def test_image_shape_from_header_znaxis_fallback(self):
        # Raw tile-compressed table header: NAXIS* is the bintable, ZNAXIS*
        # holds the image size -- prefer ZNAXIS*.
        raw = fits.Header()
        raw['NAXIS'] = 2
        raw['NAXIS1'] = 3
        raw['NAXIS2'] = 64
        raw['ZIMAGE'] = True
        raw['ZCMPTYPE'] = 'RICE_1'
        raw['ZNAXIS'] = 2
        raw['ZNAXIS1'] = 2048
        raw['ZNAXIS2'] = 1024
        self.assertEqual(image_shape_from_header(raw), (1024, 2048))

        plain = fits.Header()
        plain['NAXIS'] = 2
        plain['NAXIS1'] = 128
        plain['NAXIS2'] = 96
        self.assertEqual(image_shape_from_header(plain), (96, 128))

    def test_read_image_header_matches_compressed_and_plain(self):
        root = Path(self._get_temp_dir())
        comp = _write_coadd(
            root / 'comp.fits', instrument='ACS', filt='F555W', compress=True
        )
        plain = _write_coadd(
            root / 'plain.fits', instrument='ACS', filt='F555W', compress=False
        )
        with fits.open(comp) as hdul:
            self.assertTrue(any(isinstance(h, fits.CompImageHDU) for h in hdul))
        hc = read_image_header(comp)
        hp = read_image_header(plain)
        self.assertEqual(hc.get('instrument'), 'ACS')
        self.assertEqual(hp.get('instrument'), 'ACS')
        self.assertEqual(hc.get('filter'), 'F555W')
        self.assertEqual(hc.get('nx'), hp.get('nx'))
        self.assertEqual(hc.get('ny'), hp.get('ny'))
        self.assertIsNotNone(hc.get('wcs'))
        self.assertEqual(hc['wcs']['crval'], hp['wcs']['crval'])
        self.assertEqual(hc['wcs']['cd'], hp['wcs']['cd'])

    @override_settings(STATIC_ROOT='/tmp/wings-test-static-compressed-l3')
    def test_discover_and_preview_compressed_and_uncompressed(self):
        base = Path(self._get_temp_dir()) / 'campaign'
        ref = base / 'reduction' / 'reference' / 'group_0' / 'ref_0'
        _write_coadd(
            ref / 'coadd_0_0_wfc3_f814w_drc.fits',
            instrument='WFC3',
            filt='F814W',
            compress=True,
        )
        _write_coadd(
            ref / 'coadd_0_0_acs_f555w_drc.fits',
            instrument='ACS',
            filt='F555W',
            compress=False,
        )

        self.assertTrue(has_mosaic_coadd(base))
        mosaics = discover_mosaic_images(base)
        self.assertEqual(len(mosaics), 2)
        by_id = {row['id']: row for row in mosaics}
        self.assertIn('mosaic-wfc3-f814w', by_id)
        self.assertIn('mosaic-acs-f555w', by_id)
        for row in mosaics:
            self.assertEqual(row['nx'], 128)
            self.assertEqual(row['ny'], 96)
            self.assertEqual(row['area'], 128 * 96)

        for image_id in (None, 'mosaic-wfc3-f814w', 'mosaic-acs-f555w'):
            meta = build_preview(base, image_id=image_id, force=True, max_dim=200)
            self.assertIsNotNone(meta)
            self.assertTrue(meta.get('wcs'))
            self.assertEqual(meta['wcs'].get('orientation'), 'north_up_east_left')
            webp = Path(str((meta.get('files') or {}).get('webp') or ''))
            self.assertTrue(webp.is_file())
            self.assertGreater(webp.stat().st_size, 0)
            # Download path: resolve + open as FITS (compressed or plain).
            if image_id:
                path = resolve_display_image(base, image_id)
                self.assertIsNotNone(path)
                with fits.open(path) as hdul:
                    self.assertEqual(hdul['SCI'].data.shape, (96, 128))

    def _get_temp_dir(self) -> str:
        import tempfile

        if not hasattr(self, '_tmpdir'):
            self._tmpdir = tempfile.mkdtemp(prefix='wings_comp_l3_')
        return self._tmpdir
