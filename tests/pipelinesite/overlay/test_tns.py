import tempfile
from pathlib import Path

from django.test import SimpleTestCase

from manager.st123.tns import build_sqlite, ra_intervals, transients_on_image, _sexagesimal_degrees


_CSV = """2026-12-10 00:00:00
"objid","name_prefix","name","ra","declination","redshift","typeid","type","reporting_groupid","reporting_group","source_groupid","source_group","discoverydate","discoverymag","discmagfilter","filter","reporters","time_received","internal_names","Discovery_ADS_bibcode","Class_ADS_bibcodes","creationdate","lastmodified"
"1","SN","2020abc","0.0","0.0","0.01","3","SN Ia","1","ZTF","1","ZTF","2020-01-02 03:04:05","18.5","1","g","A. Person","2020-01-02 04:00:00","ZTF20aaaa","2020A&A...1","2020A&A...2","2020-01-02","2020-01-03"
"2","AT","2020abd","10.0","0.0","","","","","","","","2020-02-03","","","","","","","","",""
"3","SN","2020abe","359.8","0.05","0.2","","","","Group","Src","","2020-03-04 00:00:00","19.1","","r","B. Person","","int","bibd","bibc","",""
"4","AT","2020abf","0.2","0.0","","","","","Survey","","","","2020-04-05","","","","","","","","",""
"""


def _wcs():
    return {
        'crpix': [50.0, 50.0],
        'crval': [0.0, 0.0],
        'cd': [[-0.01, 0.0], [0.0, 0.01]],
        'nx': 100,
        'ny': 100,
    }


class TnsCatalogTests(SimpleTestCase):
    def test_ra_intervals_split_at_zero_hours(self):
        intervals = ra_intervals([359.8, 0.2, 0.0], 0.02)
        self.assertEqual(len(intervals), 2)
        self.assertGreater(intervals[0][0], 350.0)
        self.assertLess(intervals[1][1], 2.0)

    def test_objects_on_mosaic_keep_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = root / 'tns.csv'
            csv_path.write_text(_CSV)
            db_path = root / 'tns_public.sqlite'
            meta = build_sqlite(csv_path, db_path)
            self.assertEqual(meta['n_objects'], 4)
            self.assertEqual(meta['built_at'], '2026-12-10 00:00:00')
            overlay = transients_on_image(_wcs(), db_path=db_path)
            by_name = {row['tns_name']: row for row in overlay['objects']}
            self.assertEqual(overlay['n_on_image'], 3)
            self.assertNotIn('2020abd', by_name)
            sn = by_name['2020abc']
            self.assertEqual(sn['classification'], 'SN Ia')
            self.assertEqual(sn['discoverydate'], '2020-01-02 03:04:05')
            self.assertEqual(sn['discoverymag'], 18.5)
            self.assertEqual(sn['filter'], 'g')
            self.assertEqual(sn['reporting_group'], 'ZTF')
            self.assertEqual(sn['redshift'], 0.01)
            self.assertEqual(sn['discovery_bibcode'], '2020A&A...1')
            self.assertEqual(sn['url'], 'https://www.wis-tns.org/object/2020abc')
            self.assertEqual(by_name['2020abf']['classification'], 'Unclassified')
            self.assertIn('2020abe', by_name)
            missing = transients_on_image(_wcs(), db_path=root / 'missing.sqlite')
            self.assertFalse(missing['available'])
            self.assertEqual(missing['objects'], [])

    def test_historic_supernova_uses_sexagesimal_and_skips_duplicates(self):
        self.assertAlmostEqual(_sexagesimal_degrees('08:06:12.391', hours=True), 121.55163, places=4)
        self.assertAlmostEqual(_sexagesimal_degrees('-27:33:45.40', hours=False), -27.56261, places=4)
        historic = (
            'ID,Name,RA,DEC,Obj. Type,Redshift,Host Name,Remarks,Discovery Date (UT),Discovery Mag/Flux\n'
            '9,SN 2006mq,00:00:00.000,+00:00:00.00,SN Ia,,ESO494-026,[Discoverer=LOSS],2006-10-22 00:00:00.000,12.7\n'
            '10,SN 2020abc,00:00:01.000,+00:00:00.00,SN II,,,,\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = root / 'tns.csv'
            csv_path.write_text(_CSV)
            historic_path = root / 'historic.csv'
            historic_path.write_text(historic)
            meta = build_sqlite(csv_path, root / 'tns.sqlite', historic_csv=historic_path)
            self.assertEqual(meta['n_historic'], 1)
            overlay = transients_on_image(_wcs(), db_path=root / 'tns.sqlite')
            by_name = {row['tns_name']: row for row in overlay['objects']}
            self.assertIn('2006mq', by_name)
            self.assertEqual(by_name['2006mq']['classification'], 'SN Ia')
            self.assertEqual(by_name['2006mq']['host'], 'ESO494-026')
            self.assertEqual(by_name['2006mq']['reporters'], 'LOSS')
            self.assertEqual(by_name['2006mq']['discoverydate'], '2006-10-22 00:00:00.000')
            self.assertEqual(by_name['2020abc']['classification'], 'SN Ia')
