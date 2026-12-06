"""Separate bounded catalog coverage, exact DB drift and publication readiness."""
from research_catalog_coverage import validated
from research_expanded_integrity import reconcile,digest
MODES={'date_3000','date_1000','by_code','repeat_date_3000'}
def closeout(day,current,candidate,proof):
    old=validated(current,day);new=validated(candidate,day)
    signature=digest([new[k] for k in sorted(new)])
    modes=proof.get('modes',{})
    if (proof.get('day')!=day or proof.get('issues')!=[] or proof.get('conflicts')!=[]
        or proof.get('overlaps')!=[] or proof.get('date_query_bookends_equal') is not True
        or set(modes)!=MODES or proof.get('union_rows')!=len(new)
        or proof.get('union_concepts')!=len({r['ts_code'] for r in new.values()})
        or proof.get('whole_market_catalog_certified') is not False
        or any(v.get('semantic_sha256')!=signature or v.get('rows')!=len(new) for v in modes.values())):
        raise ValueError('bounded query proof does not match candidate')
    comparison=reconcile('kpl_concept_cons',day,current,candidate)
    added=sorted(new.keys()-old.keys())
    removed=sorted(old.keys()-new.keys())
    additions=[new[k] for k in added]
    conflicts=bool(comparison['changes'] or removed)
    missing_concepts=sorted({r['ts_code'] for r in additions}-{r['ts_code'] for r in old.values()})
    status='blocked_current_business_conflict' if conflicts else 'known_membership_gap_pending_publication' if added else 'no_business_delta'
    return dict(date=day,status=status,current_rows=len(old),current_concepts=len({r['ts_code'] for r in old.values()}),
        candidate_rows=len(new),candidate_concepts=len({r['ts_code'] for r in new.values()}),
        missing_membership_keys=len(added),missing_concept_codes=missing_concepts,
        stocks_in_added_memberships=sorted({r['con_code'] for r in additions}),
        changes=comparison['changes'],removed_keys=[list(k) for k in removed],addition_rows=additions,
        current_semantic_sha256=comparison['existing_semantic_hash'],candidate_semantic_sha256=signature,
        bounded_query_scope_verified=True,whole_market_catalog_certified=False,
        historical_availability_verified=False,production_writes=0,
        publication_ready=False,formal_publication_plan_created=False,
        source_scope='observed-code retrospective query coverage only',
        preparation_constraint='existing formal preparer requires empty target' if old and added else 'no write proposed',
        proposed_business_action='review atomic full-partition republication with backup and new provenance' if added and not conflicts else 'none',
        execution_blocked_by_conflicts=conflicts)
