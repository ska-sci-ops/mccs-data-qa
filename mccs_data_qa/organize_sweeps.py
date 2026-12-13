"""organize_sweeps.py: move loose eb-* sweep files into set_<UTC date>_<LST>/ folders (run_... for a single-station
run; convert_set.set_folder), adding calibration_set.yaml where missing. """

import argparse
import glob
import os
import shutil
import pandas as pd
from mccs_data_qa.convert_set import set_folder, write_set_yaml


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--sweeps-dir', default='sweeps')
    p.add_argument('--xlsx', default='db/calibration_sets.xlsx')
    p.add_argument('--dry-run', action='store_true')
    a = p.parse_args()

    det = pd.read_excel(a.xlsx, sheet_name='Set Details')
    by_eb = det.drop_duplicates('Observation ID').set_index('Observation ID')
    n_obs = det['Set ID'].value_counts()  # A set of one observation is a single-station run, in run_<date>_<LST>/

    for name in sorted(os.listdir(a.sweeps_dir)):
        src = f"{a.sweeps_dir}/{name}"
        eb_id = name.split('_s')[0]
        if not name.startswith('eb-') or eb_id not in by_eb.index:
            if name.startswith('eb-'):
                print(f"SKIP {name}: it is not in the sheet")
            continue
        r = by_eb.loc[eb_id]
        dst_dir = set_folder(a.sweeps_dir, r['Set ID'], r['Date (UTC)'], single=n_obs[r['Set ID']] == 1)
        print(f"MOVE {name} -> {os.path.basename(dst_dir)}/")
        if a.dry_run:
            continue
        os.makedirs(dst_dir, exist_ok=True)
        if os.path.exists(f"{dst_dir}/{name}"):
            print(f"  exists, skipping")
            continue
        shutil.move(src, dst_dir)

    for d in sorted(glob.glob(f"{a.sweeps_dir}/set_*_*") + glob.glob(f"{a.sweeps_dir}/run_*_*")):
        if os.path.exists(f"{d}/calibration_set.yaml"):
            continue
        # set_ or run_<yyyy-mm-dd>_<LST, 0.1 hr>, a run perhaps with _<station> after
        _, day, lst = os.path.basename(d).split('_')[:3]
        set_id = int(day.replace('-', '')) * 1000 + int(lst)
        rows = det[det['Set ID'] == set_id]
        files = {f.split('_s')[0]: f for f in os.listdir(d) if f.endswith('.uvx')}
        filelist = [dict(observation_id=e, station_id=r['Station ID'].lower(), file=f"{d}/{files[e]}", status='ok')
                    for e, r in rows.set_index('Observation ID').iterrows() if e in files]
        print(f"YAML {d} ({len(filelist)}/{len(rows)} files)")
        if not a.dry_run:
            write_set_yaml(d, set_id, rows, filelist, dict(vars(a), generated='retroactively by organize_sweeps'), None)


if __name__ == '__main__':
    main()
