from pathlib import Path
import tempfile
import unittest

from lib.check_links import check


class LinksTest(unittest.TestCase):
    def test_checks_real_files_and_heading_fragments(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / 'target.md'
            target.write_text('# Target\n\n## Capacity and S3\n')
            source = root / 'source.md'
            source.write_text('[good](target.md#capacity-and-s3)\n[bad](target.md#absent)\n[missing](absent.md)\n')
            count, broken = check([source])
            self.assertEqual(count, 3)
            self.assertEqual(len(broken), 2)

    def test_inbound_filter_checks_historical_anchor_without_unrelated_breaks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / 'stub.md'
            target.write_text('# Canonical\n\n## Old anchor\n')
            source = root / 'history.md'
            source.write_text('[old](stub.md#old-anchor)\n[unrelated](missing.md)\n```sh\n[example](not-real.md)\n```\n')
            count, broken = check([root], targets=[target])
            self.assertEqual(count, 1)
            self.assertEqual(broken, [])
