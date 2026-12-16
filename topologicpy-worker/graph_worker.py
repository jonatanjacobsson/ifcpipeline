"""RQ worker class for this container: fails the job a killed predecessor left behind.

If the kernel OOM-kills the worker process, its job stays "started" until the job's own
timeout (up to 2 h) and every caller polling it waits that long. The container restarts with
the same hostname and runs one worker, so an older worker registered under this hostname is
dead and its job abandoned. Workers on other hosts are left alone.
"""

from rq.exceptions import NoSuchJobError
from rq.job import JobStatus
from rq.registry import StartedJobRegistry
from rq.worker import SimpleWorker


class GraphWorker(SimpleWorker):
    def bootstrap(self, *args, **kwargs):
        super().bootstrap(*args, **kwargs)
        try:
            self._fail_abandoned_jobs()
        except Exception:
            self.log.warning("Could not clean up abandoned jobs", exc_info=True)

    def _fail_abandoned_jobs(self) -> None:
        for queue in self.queues:
            registry = StartedJobRegistry(queue=queue)
            for worker in self.all(queue=queue):
                if worker.name == self.name or worker.hostname != self.hostname:
                    continue
                try:
                    job = worker.get_current_job()
                except NoSuchJobError:
                    continue
                if job is None or job.worker_name != worker.name or job.get_status() != JobStatus.STARTED:
                    continue
                self.log.warning("Job %s was abandoned by worker %s", job.id, worker.name)
                # Expire its executions ("<job id>:<execution id>"); RQ's own cleanup then fails or retries it.
                for member in self.connection.zrange(registry.key, 0, -1):
                    if member.decode().split(":")[0] == job.id:
                        self.connection.zadd(registry.key, {member: 1}, xx=True)
            registry.cleanup()
