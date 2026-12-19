# garz.ai Secrets

Encrypted secrets consumed by the `garz-ai-secrets` Argo CD app.

- `regcred.enc.yaml`: DOCR pull credentials for `registry.digitalocean.com/sendouq/garz-ai`.
- `mcallen-embeddings.enc.yaml`: Secret `mcallen-embeddings` with key `api-key`, the embeddings API key the `mcallen` chart mounts for live semantic search.
- `mcallen-jev.enc.yaml` holds the dedicated Valley Table TypeSafe credential in
  Secret `mcallen-jev`, key `api-key`. Sync it before enabling Jev filtering in
  the `mcallen` chart. Keep the shared TypeSafe credential out of Valley Table.

Regenerate with the repo SOPS age key and the shared registry read token if the registry credential rotates.
