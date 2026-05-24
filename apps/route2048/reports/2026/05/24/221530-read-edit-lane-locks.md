# route2048 control-plane read/edit lane lock split

## Goal

`waiting_for_user` の worker がある lane でも、読み取り中心の legacy revalidation と discovery は止めずに進められるようにした。修正、release、integration は従来どおり同じ lane の判断待ち worker で止める。

## Implementation

- `control_plane.py` に edit lock と read lock を分離した。
- edit lock は `running` / `needs_attention` / `waiting_for_user` をブロック対象にする。
- read lock は `running` / `needs_attention` のみをブロック対象にする。
- legacy revalidation、discovery、digest の dispatchable 判定は read lock を使うようにした。
- autonomous fix、pending fix、release/integration 系の候補判定は edit lock を維持した。
- 同一 heartbeat 内では、dispatch 済みの lane を read/edit の両方に追加し、1 回の run で同じ lane に複数 worker を投げないようにした。
- digest に read-only 探索ブロック lane と edit ブロック lane の件数を追加した。
- `approvals.json` による exact legacy finding の read-only revalidation 承認をサポートした。これは製品編集や自動修正の承認ではなく、worker が safe fix candidate を返した場合も別途 `needs_user` に戻す。
- heartbeat prompt に、waiting worker は edit/fix/release を止めるが read-only revalidation/discovery は止めない旨を反映した。

## Changed Files

- `apps/route2048/control_plane.py`
- `apps/route2048/CONTROL_PLANE.md`
- `/Users/takatoshi/.codex/automations/route2048-automation-control-plane-heartbeat/automation.toml`

## Impact

判断待ちの finding が main/client/deploy/runtime/payments などに残っていても、次の heartbeat は読み取り再検証や新規探索を選べる。現状の digest では edit block が残る一方、read block は 0 件になっており、dry-run では 5 件の read-only legacy revalidation worker を dispatch できることを確認した。

既存の scheduler policy では、未投入の legacy revalidation が新規 discovery より先に選ばれる。そのため `client-app-routes` の新規 discovery も候補には出るが、今の dry-run では legacy revalidation 5 件が先に選択された。

## Verification

- `python3 -m py_compile apps/route2048/control_plane.py`
- `python3 apps/route2048/control_plane.py validate --json`
  - `ok: true`
  - `dispatchable_legacy_unblocked: 20`
  - `running_workers: 0`
  - `waiting_workers: 12`
- `python3 apps/route2048/control_plane.py digest --json`
  - `read_excluded_routing_keys: []`
  - `edit_excluded_routing_keys: 18 lanes`
  - `next_discovery: discovery-20260524-client-app-routes`
- `python3 apps/route2048/control_plane.py run-once --dry-run --sandbox workspace-write --allow-staging-deploy --max-worker-dispatches 5 --json`
  - `action: dispatch_batch`
  - `dispatch_count: 5`
  - `mutated: false`

## Open Issues

- この検証では実 worker は起動していない。`run-once` の dry-run で dispatch plan だけ確認した。
- `apps/route2048/approvals.json` は運用 state として未追跡のまま残している。commit 対象には含めていない。
- 既存 queue / worker registry / notification state / 過去 report の未追跡差分は今回の実装範囲外。

## Resume

次に実運用確認する場合は、control-plane heartbeat または以下を dry-run なしで 1 回だけ実行し、worker registry に detached worker が増えること、次回 heartbeat で result sync できることを確認する。

```bash
python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --allow-staging-deploy --send-gmail --json
```
