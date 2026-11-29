No change to the service was needed: the recall gate received 409 `model_index_mismatch` from the canary before any user traffic reached it, and Flagger rolled the release back after two failed checks.

Changes to the drill itself: after a failed release the branch is reset, and the reset spec equals the last promoted one, so Flagger starts no new analysis and the canary stays `Failed` until the next release. The first version of the drill waited for `Succeeded` and timed out; it now waits until Flux has applied the reset.

Not done yet: the correct path for a model change, end to end. That path is to build a new index with the new model (`MODEL=bge-small-en-v1.5 scripts/index.sh <build id>`), let the load job register it, and change the image tag and `PLUMBLINE_INDEX_VERSION` in one commit. Embedding 300,000 passages with bge-small-en-v1.5 on the local machine was estimated at about three times the 3 hours the first model took, so it was left for later.
