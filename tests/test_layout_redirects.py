"""The layout's redirects reach live.

The incremental sync only ever made redirects for its own moves and deletes,
so a redirects.json written alongside the layout would never reach the site.
`layout_redirects` carries every entry, as site-relative pairs
(apply_redirects adds the site's physical path back, and writes only what
the site lacks). Sending only what the previous export lacked assumed the
site already held the rest; a site whose store holds an older form of them
never got the new ones.
"""

from collective.ploneexportimportdelta.classify import layout_redirects

import pytest


class TestLayoutRedirects:
    def test_redirects_become_site_relative_pairs(self):
        assert layout_redirects(
            {"/site/news/x": "/site/articles/x", "/site/gone": "/site"}, "/site"
        ) == [("/news/x", "/articles/x"), ("/gone", "/")]

    def test_a_redirect_outside_the_site_fails_loudly(self):
        with pytest.raises(ValueError, match="/old_root/mnt/site/a"):
            layout_redirects({"/old_root/mnt/site/a": "/site/b"}, "/site")
