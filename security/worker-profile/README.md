# External qualification authority

`profile.json` pins the exact merged source of
[victron-venus/terraform-cloudflare-inverter-gateway](https://github.com/victron-venus/terraform-cloudflare-inverter-gateway/tree/ba85e6a6689b6057da0d5f43931506aa1f9f936e).
The shared builder and runtime are not forked here. The adapter stages only the
listed source files, verifies each SHA-256, and executes them in an isolated
Python interpreter. The MIT notice is preserved in `SHARED-MIT-LICENSE`.
The provider's upstream license/notice remain in that source and in its build
output; they are not relicensed by this repository.

The [qualification run 49019930551](https://github.com/victron-venus/terraform-cloudflare-inverter-gateway/actions/runs/49019930551)
completed all 397 package tests across sixteen disjoint shards, the source
vulnerability analysis and the real TLS boundary tests under both Terraform and
OpenTofu. Its tested PR head was `2d2406821594c92ff4472f00863b6b5091466628`;
the merge `ba85e6a6689b6057da0d5f43931506aa1f9f936e` preserves that tree.
The workflow's synthetic merge checkout, recorded in every original receipt,
was `a4ae5bde8d2f7f3cb6d528b74df05c8a0219c01d`.

This is a re-qualification, not a re-pin. It supersedes the previous authority
(`648f853b9eaed2cd5640c428c18df3952cb0c2f9`, tested head
`a4e66772b7c3b1737c5cff89979843477d823126`, binary
`99331c0f0c0c79d21bee25c2345ef06984b7309411fec0ca6038d24b877846d0` built by
Go 1.27.4). The shared builder changed with the derivative itself, so the earlier
receipts no longer describe the scripts EPG now stages; a fresh run was required
rather than a new hash over the old evidence.

The sixteen original GitHub artifact ZIPs are retained without modification.
Their artifact IDs and GitHub SHA-256 digests are pinned. The shared reconciler
checks each original context, complete package inventory, individual log digest
and success result, and requires a disjoint complete union. Reusing that original
qualification ID means reusing those tests of those exact source/module/script
inputs; it does not claim tests ran again in the EPG workflow.

`qualified-provenance.json` is the original final production build record. The
final artifact's GitHub ID/digest is also recorded. Critically, the expected
production binary hash is an independent checked-in pin:
`54d0f99a7b4ece1ab2bb2d0ee35fcfd6882a98dd272f85f575232d880bc5e645`.
A provider supplied with its own matching JSON is insufficient. EPG rebuilds
with the same Go 1.27.5, Linux amd64, CGO disabled, `-trimpath`, `-buildvcs=false`,
version linker input, and unchanged modules. A mismatch fails qualification;
it must never be repaired by automatically updating the expected hash.

The adapter then independently exercises both EPG Worker schemas/mock plans
and the shared runtime's real TLS tests. Mock plans do not contact an account,
publish a Worker, migrate state or prove live cloud/device acceptance.
The derivative label in the source qualification record is retained exactly as
produced. This profile rebuilds from pinned source and does not download, publish
or overwrite an immutable provider release. The original final artifact contains
qualification metadata and logs; the independently pinned binary digest is
checked against EPG's new build before its Worker plan and TLS checks.
