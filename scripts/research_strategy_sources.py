"""Hashed event, identity and concept sources for native decision-core research.

This is not a CLI/database/substitute-preview emulator or a new universe rule.
The original v1 event model, v3 historical identity map and predeclared effective
raw sources remain separate from strict research-admission blockers. Native
concept algorithms and their row-order dependence are deliberately preserved.
"""
from copy import deepcopy
from pathlib import Path

import pandas as pd

from capture_factor_snapshot import read, sha, verify
from research_non_st_universe import validate_st_snapshot

ROOT = Path(__file__).resolve().parents[1]
CONCEPT_COLUMNS = ['trade_date', 'ts_code', 'name', 'con_code', 'hot_num']
RAW_EVENT_COLUMNS = ['trade_date', 'ts_code', 'tag', 'lu_time', 'bid_amount',
                     'status', 'limit_order', 'lu_limit_order', 'theme']


def checked_rows(rows, columns, day, *, keys=None):
    """SQL projection only: retain serialized source values and original order."""
    if not isinstance(rows, list):
        raise ValueError('frozen source must be a record list')
    projected, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or not set(columns) <= set(row):
            raise ValueError('frozen source field missing')
        if row['trade_date'] != day:
            raise ValueError('frozen source date mismatch')
        if keys:
            key = tuple(row[name] for name in keys)
            if key in seen:
                raise ValueError('duplicate source business key')
            seen.add(key)
        projected.append({name: row[name] for name in columns})
    return pd.DataFrame(projected, columns=columns)


def identity_index(records, events):
    expected = {(r['trade_date'], r['ts_code']) for r in events}
    if len(expected) != len(events):
        raise ValueError('duplicate normalized event')
    result = {}
    for record in records:
        key = tuple(record['event_key'])
        if (len(key) != 2 or key in result or record['date'] != key[0]
                or record['symbol'] != key[1]):
            raise ValueError('invalid historical identity key')
        result[key] = {k: deepcopy(v) for k, v in record.items() if k != 'event_key'}
    if set(result) != expected:
        raise ValueError('historical identity closure mismatch')
    return result


def preview_flags(database_kpl_count, database_limit_count,
                  effective_kpl_count, effective_limit_count):
    values = (database_kpl_count, database_limit_count, effective_kpl_count, effective_limit_count)
    if any(type(x) is not int or x < 0 for x in values):
        raise ValueError('invalid source count')
    return dict(database_kpl_rows=database_kpl_count, database_limit_rows=database_limit_count,
        effective_kpl_rows=effective_kpl_count, effective_limit_rows=effective_limit_count,
        native_cli_preview_required_on_frozen_database=database_kpl_count == 0 and database_limit_count > 0,
        native_cli_both_event_sources_empty=database_kpl_count == database_limit_count == 0,
        effective_preview_required=effective_kpl_count == 0 and effective_limit_count > 0,
        substitute_path_executed=False)


class FrozenStrategySources:
    """Load only named, hashed prior sources; expose copies for permutation runs."""
    def __init__(self, factor_root=None, *, root=ROOT):
        self.root = Path(root).resolve()
        self.factor_root = Path(factor_root or self.root / 'reports/factor_snapshot_20261028').resolve()
        if not self.factor_root.is_relative_to(self.root / 'reports'):
            raise ValueError('factor snapshot must be a research directory')
        self.factor_manifest_sha256 = sha(self.factor_root / 'checksums.json')
        self.factor_manifest = verify(self.factor_root)
        if sha(self.factor_root / 'checksums.json') != self.factor_manifest_sha256:
            raise ValueError('factor manifest changed during verification')
        self.plan = read(self.factor_root / 'frozen/plan.json')
        self.source_refs = {}
        self._record(self.factor_root / 'checksums.json')
        self._record(self.factor_root / 'frozen/plan.json')
        self._record(self.factor_root / 'capture/summary.json')
        meta = read(self.factor_root / 'capture/summary.json')
        if meta['status'] != 'raw_snapshot_captured':
            raise ValueError('factor capture incomplete')
        self.signal_days = list(self.plan['signal_days'])
        self.dependency_days = list(self.plan['dependency_dates'])
        self.previous = dict(self.plan['previous'])
        self.event_records = self._inherited('events', 'normalized_events.json')
        self.identities = identity_index(self._inherited('identity', 'replay/identities.json'), self.event_records)
        self.scope = self._inherited('identity', 'replay/scope_audit.json')
        if (len(self.event_records) != 4315 or len(self.signal_days) != 43 or len(self.dependency_days) != 44
                or self.scope['policy_id'] != 'research_identity_corrections_v3'
                or len(self.scope['issues']) != 5 or self.scope['status'] != 'blocked'):
            raise ValueError('fixed event/strict identity profile changed')
        if (len(self.scope['audit']) != len(self.event_records)
                or {tuple((r['date'], r['symbol'])) for r in self.scope['audit']} != set(self.identities)):
            raise ValueError('scope audit key closure mismatch')
        self.events = pd.DataFrame(deepcopy(self.event_records))
        self.raw, self.concepts, self.preview_audit, self.origins = {}, {}, {}, {}
        for day in self.dependency_days:
            effective, origin = {}, {}
            for endpoint in ('kpl_list', 'limit_list_d'):
                item = self.plan['effective_event_sources'][day + ':' + endpoint]
                effective[endpoint] = self._inherited(item['inherited_label'], item['path'])
                origin[endpoint] = deepcopy(item)
            db_kpl = self._inherited('events', 'raw/kpl_list_' + day + '.json')
            db_limit = self._inherited('events', 'raw/limit_list_d_' + day + '.json')
            self.raw[day] = checked_rows(effective['kpl_list'], RAW_EVENT_COLUMNS, day,
                                         keys=('trade_date', 'ts_code', 'tag'))
            item = meta['effective_concepts'][day]
            if item['origin'] == 'frozen_unmerged_candidate':
                members = self._inherited(item['inherited_label'], item['path'])
            elif item['origin'] == 'database_snapshot':
                path = self.factor_root / 'capture' / item['path']
                if not path.resolve().is_relative_to(self.factor_root / 'capture'):
                    raise ValueError('concept capture path escapes root')
                self._record(path); members = read(path)
            else:
                raise ValueError('unrecognized effective concept source')
            self.concepts[day] = checked_rows(members, CONCEPT_COLUMNS, day,
                                              keys=('trade_date', 'ts_code', 'con_code'))
            origin['kpl_concept_cons'] = deepcopy(item)
            self.origins[day] = origin
            self.preview_audit[day] = preview_flags(len(db_kpl), len(db_limit),
                                                   len(effective['kpl_list']), len(effective['limit_list_d']))
        self.st_snapshots = {day: self._inherited('repairs', 'st_snapshots/' + day + '.json')
                             for day in self.dependency_days}
        for day, snapshot in self.st_snapshots.items():
            validate_st_snapshot(day, snapshot)
        integrity = self._inherited('events', 'summary.json')
        self.lineage_issues = [r for r in integrity['lineage'] if r['issues']]
        self.promotion_summary = self._inherited('promotion', 'replay/summary.json')
        self.catalog_summary = self._inherited('catalog', 'replay/summary.json')
        self.catalog_days = list(self.plan['policy']['inherited_blockers']['unverified_catalog_days'])
        if (len(self.lineage_issues) != 4 or self.promotion_summary['numeric_verified_days'] != 38
                or len(self.promotion_summary['blocked_dependency_days']) != 5
                or self.catalog_days != ['20260817', '20260824']
                or self.catalog_summary['whole_market_catalog_certified'] is not False):
            raise ValueError('inherited admission blockers changed')
        self.profile = dict(
            event_model='limit_event_normalized_v1', event_rows=4315,
            identity_policy='research_identity_corrections_v3', strict_identity_event_issues=deepcopy(self.scope['issues']),
            context_universe='full native market context; no non-ST research context filter applied',
            identity_map_is_explicit_research_override=True,
            event_source_selection='unchanged prior predeclared effective sources, including unmerged candidates',
            concept_algorithm='actual native consumer functions; no deterministic research replacement',
            multi_axis_event_profile_applied=False, cohort_suspension_rule_applied=False,
            concept_determinism_override_applied=False, native_cli_executed=False,
            substitute_path_executed=False, strict_project_admission=False,
            historical_availability='unverified reconstruction',
            unverified_catalog_days=self.catalog_days,
            source_lineage_issues=deepcopy(self.lineage_issues),
            strict_promotion_complete_days=38,
            strict_promotion_blocked_days=list(self.promotion_summary['blocked_dependency_days']),
            database_preview_days=[d for d in self.dependency_days
                if self.preview_audit[d]['native_cli_preview_required_on_frozen_database']],
            database_both_sources_empty_days=[d for d in self.dependency_days
                if self.preview_audit[d]['native_cli_both_event_sources_empty']],
            effective_preview_days=[d for d in self.dependency_days if self.preview_audit[d]['effective_preview_required']])

    def _record(self, path):
        path = Path(path).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError('source path escapes project')
        digest = sha(path)
        if path.is_relative_to(self.factor_root):
            relative = str(path.relative_to(self.factor_root))
            expected = (self.factor_manifest_sha256 if relative == 'checksums.json'
                        else self.factor_manifest.get(relative))
            if expected is None or digest != expected:
                raise ValueError('factor snapshot file changed')
        self.source_refs[str(path.relative_to(self.root))] = digest

    def _inherited(self, label, name):
        item = self.plan['inherited'][label]
        if name not in item['files']:
            raise ValueError('undeclared inherited source')
        base = (self.root / item['relative_root']).resolve()
        path = (base / name).resolve()
        if (not base.is_relative_to(self.root / 'reports') or not path.is_relative_to(base)
                or sha(base / 'checksums.json') != item['manifest_sha256']
                or sha(path) != item['files'][name]):
            raise ValueError('inherited source changed')
        self._record(base / 'checksums.json'); self._record(path)
        return read(path)

    def verify_inputs(self):
        if any(sha(self.root / name) != value for name, value in self.source_refs.items()):
            raise ValueError('source inputs changed during replay')

    def identity_map(self, day):
        if day not in self.dependency_days:
            raise ValueError('day outside frozen dependencies')
        return {code: deepcopy(value) for (date, code), value in self.identities.items() if date == day}

    def gate_audit(self, day):
        if day not in self.signal_days:
            raise ValueError('day outside fixed signal window')
        deps = {day, self.previous[day]}
        return dict(day=day, previous=self.previous[day], strict_project_admission=False,
            historical_availability='unverified reconstruction', identity_profile=self.scope['policy_id'],
            inherited_global_identity_event_issues=5,
            identity_event_issues_in_dependencies=[deepcopy(r) for r in self.scope['issues'] if r['date'] in deps],
            unverified_catalog_dependencies=sorted(deps & set(self.catalog_days)),
            source_lineage_issues_in_dependencies=[deepcopy(r) for r in self.lineage_issues if r['date'] in deps],
            strict_promotion_dependency_blocked=day in self.promotion_summary['blocked_dependency_days'],
            preview_branch_comparison={d: deepcopy(self.preview_audit[d]) for d in sorted(deps)},
            effective_source_origins={d: deepcopy(self.origins[d]) for d in sorted(deps)},
            native_cli_executed=False, substitute_path_executed=False)
