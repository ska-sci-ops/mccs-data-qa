from astropy.utils import iers

# Use the IERS-A table bundled in astropy-iers-data and never download. Otherwise, once
# that table is >30 days old, astropy re-fetches finals2000A.all on every run: it always
# starts from the bundled file and refreshes with cache="update", so its cache is never
# reused. Predicted UT1 that is a few months old is off by well under an arcsecond on the
# sky, which is irrelevant here. Run `uv lock --upgrade-package astropy-iers-data` to refresh.
iers.conf.auto_download = False
iers.conf.auto_max_age = None
