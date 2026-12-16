# Acceptance

All checks were measured on 2026-12-15 on the real node: k3s v1.37.3+k3s1 on a
t3.small in eu-north-1, Flux v2.10.2. Times are UTC. The node clock is synced
to the Amazon Time Sync Service (169.254.169.123), 2 µs from NTP.

The cluster timeline comes from [`tools/acceptance_node.sh`](../tools/acceptance_node.sh).
It runs on the node through Session Manager, only reads the cluster, and polls
every 2 seconds. Merge times are the pull requests' `mergedAt` values from GitHub.

| Criterion | Result |
|---|---|
| A digest change runs in the cluster within ~3 min | **96 s** from merge to 2 new pods ready, old pods gone |
| `git revert` rolls back | **75 s** from merging the revert to the old digest running |
| A tag-only pod is rejected, error saved | rejected by `digest-only-images` (error below) |
| Attestation verify passes | provenance and SBOM verified, locally and on both PRs (`verify-digest`) |
| The SBOM is a workflow artifact | `sbom-<commit>` artifact of `app.yml`, CycloneDX 1.7 |
| A fresh node converges without manual `kubectl` | **4 min 11 s** from bootstrap start to the app Ready |

## 1. Digest change ([#11](https://github.com/pdobesh/project42/pull/11))

The pull request changed `deploy/app/kustomization.yaml` from `sha256:86306d0c…`
to `sha256:1724aa44ff97…`. That image was built and published by `app.yml` on
main at 223fbbb. `tools/bump_digest.py --verify` wrote the digest and checked
the attestations first.

| Time | +s | Event |
|---|---|---|
| 14:45:23 | 0 | #11 merged (f4f65fd) |
| 14:46:19 | 56 | source-controller fetched `main@sha1:f4f65fd…` |
| 14:46:49 | 86 | the Deployment spec has the new digest |
| 14:46:58 | 95 | rollout complete: 2/2 updated replicas ready |
| 14:46:59 | 96 | only the 2 new pods are left |

Most of the time is the GitRepository poll (`interval: 1m`), then the `app`
Kustomization waits for `policy` (`dependsOn`). The rollout itself takes
9 seconds (`maxUnavailable: 0`, `maxSurge: 1`, startup probe every 2 s).

## 2. Rollback by `git revert` ([#12](https://github.com/pdobesh/project42/pull/12))

`git revert f4f65fd` on a branch, then a normal pull request (main accepts
nothing else). CI ran on the revert like on any change.

| Time | +s | Event |
|---|---|---|
| 14:50:41 | 0 | #12 merged (29ac29c) |
| 14:51:19 | 38 | source-controller fetched `main@sha1:29ac29c…` |
| 14:51:48 | 67 | the Deployment spec has `sha256:86306d0c…` again |
| 14:51:56 | 75 | rollout complete, only the 2 rolled-back pods are left |

## 3. Tag-only pod rejected

The test pod meets Pod Security "restricted", so only the image reference is
wrong. It was created as a server-side dry run in the namespace `app` on the
node, at 14:44:37:

```
Error from server (Forbidden): error when creating "STDIN": pods "tag-only" is forbidden: ValidatingAdmissionPolicy 'digest-only-images' with binding 'digest-only-images' denied request: images must be pinned by digest (name@sha256:...), not by tag: ghcr.io/pdobesh/project42:latest
```

The `flux` job in `gitops.yml` repeats this on kind for every pull request.

## 4. Attestations

`gh attestation verify` for `ghcr.io/pdobesh/project42@sha256:1724aa44ff97…`,
with `--signer-workflow pdobesh/project42/.github/workflows/app.yml`,
`--source-ref refs/heads/main` and `--deny-self-hosted-runners`:

| Predicate | Result |
|---|---|
| `https://slsa.dev/provenance/v1` | verified: app.yml@refs/heads/main, commit 223fbbb, github-hosted runner |
| `https://cyclonedx.org/bom` | verified: the same signer; CycloneDX 1.7, 33 components |

The `verify-digest` check ran the same verification on #11 (new digest) and #12
(old digest) before they could be merged. The ruleset requires that check.

## 5. SBOM as a workflow artifact

`app.yml` run [49531806178](https://github.com/pdobesh/project42/actions/runs/49531806178)
(main, 223fbbb) uploaded these artifacts:

| Artifact | Size | Kept until |
|---|---|---|
| `sbom-223fbbbc949721117367f5ac0291032c8f153c41` | 5712 B | 2027-03-15 |
| `image-223fbbbc949721117367f5ac0291032c8f153c41` | 28 MB | 2026-12-16 |

The publish job checks the SBOM's sha256 against the one the build job
recorded, then attests that same file. So the artifact is the SBOM in the
attestation.

## 6. Fresh node without manual `kubectl`

The node was replaced by the `infra` workflow (run
[49563123468](https://github.com/pdobesh/project42/actions/runs/49563123468),
after #10 changed `user_data`). Nobody logged in to it. Its console log shows:

| Time | Event |
|---|---|
| 14:30:55 | instance launched by `terraform apply` |
| 14:31:07 | `bootstrap start` (user_data) |
| | k3s up, node Ready, Flux CRDs established, controllers rolled out |
| 14:35:18 | Kustomization `app` Ready (health-checked), `bootstrap done` |

That is 4 min 11 s from bootstrap start: Flux installed from git
(`deploy/flux-system`), then `policy` and `app` reconciled from main.

The first node did not converge. Its pod network was the k3s default
10.42.0.0/16, the same as the VPC. A pod got 10.42.0.2, the VPC DNS resolver, and
source-controller never became ready. #10 moved pods to 10.244.0.0/16, and the
replacement node above is the result.
