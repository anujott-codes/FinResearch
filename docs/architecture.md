# FinResearch architecture

```mermaid
flowchart LR
    Browser -->|HTTPS| Nginx
    Nginx -->|Pages| Next[Next.js]
    Nginx -->|REST and bearer SSE| API[FastAPI]
    API -->|Durable status and evidence| PG[(PostgreSQL)]
    API --> Broker[(Redis broker and control)]
    Broker --> Ingestion[Ingestion worker]
    Broker --> Research[Research worker]
    Ingestion --> SEC[SEC EDGAR]
    Ingestion --> S3[(S3 originals)]
    Ingestion --> PG
    Research --> PG
    Ingestion --> Chroma[(Chroma)]
    Research --> Chroma
    API --> Chroma
    Ingestion --> Provider[Hosted model provider]
    Research --> Provider
    API --> Provider
    API --> Cache[(Redis cache)]
```

Nginx serves as the browser origin and the only public web entry point in
production. The web application reads verified facts, excerpts, charts and
citations through the authorized API. PostgreSQL and S3 are the sources for
recovery. Replace S3 with MinIO for the local Compose demo.

See the [deployment decision](adr/0005-web-and-single-instance-deployment.md)
and [deployment and recovery runbook](m7_deployment.md).
