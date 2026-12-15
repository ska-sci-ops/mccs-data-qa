import json

import yaml

from mccs_data_qa.reports.ui import calsets


def test_folder_set_row(tmp_path):
    """ The folder table row comes from the set's yaml (LST from the Set ID) and its QA mark. """
    d = tmp_path / 'set_2026-11-17_110'
    (d / 'reports').mkdir(parents=True)
    details = [
        {'Station ID': 's8-1', 'Day/Night (AWST)': 'Day', 'Perth Local Time (AWST)': '2026-11-17T17:31:00.000',
         'n_timesteps': 1},
        {'Station ID': 's8-6', 'Day/Night (AWST)': 'Day', 'Perth Local Time (AWST)': '2026-11-17T17:30:08.068',
         'n_timesteps': 3},
    ]
    (d / calsets.SET_YAML).write_text(yaml.safe_dump({'set_id': 20261117110, 'set_details': details}))
    (d / 'reports' / 'set_qa.json').write_text(json.dumps({'status': 'degraded'}))

    row = calsets.folder_set_row(d)
    assert row['name'] == d.name
    assert row['lst'] == 11.0
    assert row['day'] == 'Day'
    assert row['n_obs'] == 2
    assert row['awst'] == '2026-11-17T17:30:08.068'  # The first observation's start
    assert row['n_timesteps'] == 3  # The most
    assert row['qa'] == 'degraded'
    assert row['reports'] == []


def test_folder_set_row_old_yaml(tmp_path):
    """ A set yaml without times or timesteps leaves those cells empty. """
    d = tmp_path / 'set_2026-11-17_110'
    d.mkdir()
    (d / calsets.SET_YAML).write_text(yaml.safe_dump({'set_id': 20261117110, 'set_details': [{'Station ID': 's8-1'}]}))
    row = calsets.folder_set_row(d)
    assert row['awst'] is None
    assert row['n_timesteps'] is None


def test_folder_columns():
    """ The folder table has AWST and Timesteps columns, and only the tags are editable. """
    from mccs_data_qa.reports.ui.report_ui import folder_columns

    cols = folder_columns()
    fields = [c['field'] for c in cols]
    assert {'awst', 'n_timesteps'} <= set(fields)
    assert [c['field'] for c in cols if c.get('editable')] == ['tags']


def test_save_tags_from_table(tmp_path, monkeypatch):
    """ Tags typed in the folder table are saved cleaned, and the stored tags come back for the row. """
    from mccs_data_qa.reports.ui.report_ui import CalibrationPage

    monkeypatch.setitem(calsets.STATE, 'db', tmp_path / 'db')
    d = tmp_path / 'set_2026-11-17_110'
    page = CalibrationPage.__new__(CalibrationPage)  # No UI: save_table_cell() only touches the tags file
    assert page.save_table_cell(d, 'tags', ['DCP', 'Night!']) == {'tags': ['dcp', 'night']}
    assert calsets.set_tags(d.name) == ['dcp', 'night']
    assert page.save_table_cell(d, 'tags', []) == {'tags': []}
    assert d.name not in calsets.all_set_tags()


def test_set_columns_tags_editable():
    """ The Browse sets grid edits tags in the cell too, and only tags. """
    from mccs_data_qa.reports.ui.report_ui import set_columns

    assert [c['field'] for c in set_columns() if c.get('editable')] == ['tags']
