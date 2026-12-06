from celery import Celery

from app.core.config import IngestionSettings

app = Celery("finresearch", include=["app.workers.tasks", "app.workers.research_tasks"])
settings = IngestionSettings()
app.conf.update(
    broker_url=settings.ingestion_broker_url.get_secret_value(),
    broker_pool_limit=0,
    broker_connection_timeout=2,
    broker_transport_options={
        "visibility_timeout": 900,
        "socket_connect_timeout": 2,
        "socket_timeout": 2,
        "retry_on_timeout": False,
    },
    task_routes={"finresearch.research": {"queue": "finresearch_research"}},
    task_default_queue="finresearch_ingestion",
    task_serializer="json",
    accept_content=["json"],
    task_ignore_result=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    task_time_limit=600,
    task_publish_retry=False,
    worker_prefetch_multiplier=1,
    worker_pool_start_method="spawn",
    worker_eta_task_limit=100,
    worker_max_tasks_per_child=8,
)
