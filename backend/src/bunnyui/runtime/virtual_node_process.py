"""The session service as one supervised process, which runs only while an endpoint needs it."""

import asyncio
import multiprocessing
import signal
import time
from collections.abc import Callable
from contextlib import suppress
from multiprocessing.process import BaseProcess
from pathlib import Path
from threading import Event, Thread

from bunnyui.domain.observations import utc_now
from bunnyui.domain.sources import SourceError
from bunnyui.domain.virtual_nodes import VirtualNodeError, VirtualNodeStatus
from bunnyui.ports.publications import PortReport, PublicationRuntime
from bunnyui.ports.virtual_nodes import ReplayPacket, SessionPlan, VirtualNodeRuntime
from bunnyui.runtime.config import Config
from bunnyui.runtime.source_supervisor import source_process_lock
from bunnyui.runtime.virtual_node_link import apps_path, parent_alive, socket_path
from bunnyui.runtime.virtual_node_server import VirtualNodeServer
from bunnyui.storage.database import Database
from bunnyui.storage.publications import PostgresPublicationRepository
from bunnyui.storage.virtual_nodes import PostgresVirtualNodeRepository
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError

LOCK_NAME = "virtual-nodes"
PLAN_SECONDS = 2.0
TICK_SECONDS = 1.0
REPORT_SECONDS = 5.0
STOP_SECONDS = 8.0
MAX_RESTART_SECONDS = 60.0


async def serve(
    server: VirtualNodeServer,
    runtime: VirtualNodeRuntime,
    stop: asyncio.Event,
    *,
    names: PublicationRuntime | None = None,
    plan_seconds: float = PLAN_SECONDS,
) -> None:
    """Follow the stored endpoints. A database outage keeps the last known ones open."""

    async def follow() -> None:
        reported_at, reported = 0.0, dict[str, VirtualNodeStatus]()
        ports = dict[str, PortReport]()
        while True:
            with suppress(SQLAlchemyError):
                await server.apply(await asyncio.to_thread(runtime.plan, server.cached()))
                statuses, now = server.statuses(), asyncio.get_running_loop().time()
                present = server.ports()
                if (
                    now - reported_at >= REPORT_SECONDS
                    or _changed(reported, statuses)
                    or ports != present
                ):
                    await asyncio.to_thread(runtime.report, statuses, utc_now())
                    if names is not None:
                        await asyncio.to_thread(names.report_ports, present, utc_now())
                    reported_at, reported, ports = now, statuses, present
            await asyncio.sleep(plan_seconds)

    async def watch() -> None:
        while parent_alive():
            server.tick()
            await asyncio.sleep(TICK_SECONDS)

    async def check_replay(cached: tuple[ReplayPacket, ...]) -> SessionPlan | None:
        try:
            async with asyncio.timeout(2):
                return await asyncio.to_thread(runtime.plan, cached)
        except SQLAlchemyError, TimeoutError:
            return None

    await server.start(check_replay)
    tasks = [asyncio.create_task(work) for work in (follow(), watch(), stop.wait())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            await task
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        ended = {
            node_id: VirtualNodeStatus(refusals=status.refusals)
            for node_id, status in server.statuses().items()
        }
        await server.close()
        # The addresses of the apps must not outlive their sessions.
        with suppress(SQLAlchemyError):
            await asyncio.to_thread(runtime.report, ended, utc_now())
            if names is not None:
                await asyncio.to_thread(names.report_ports, server.ports(), utc_now())


def _changed(before: dict[str, VirtualNodeStatus], after: dict[str, VirtualNodeStatus]) -> bool:
    def facts(statuses: dict[str, VirtualNodeStatus]) -> dict[str, object]:
        return {
            node_id: (item.state, item.code, item.addresses, item.radio_ready, item.sessions)
            for node_id, item in statuses.items()
        }

    return facts(before) != facts(after)


def _service(config: Config, url: URL, schema: str) -> None:
    """Spawn entry: never print addresses, payloads, or database details."""
    assert config.runtime_dir is not None
    database = Database(url, schema=schema)
    try:
        # Held until the process exits, so no second service can take the socket.
        source_process_lock(config.runtime_dir / "locks", LOCK_NAME)

        async def session(directory: Path) -> None:
            stop = asyncio.Event()
            for signum in (signal.SIGTERM, signal.SIGINT):
                asyncio.get_running_loop().add_signal_handler(signum, stop.set)
            server = VirtualNodeServer(
                socket_path(directory),
                lan=config.virtual_node_lan_address,
                tailnet=config.virtual_node_tailnet_address,
                container_endpoint=config.virtual_node_published,
                published=apps_path(config.publisher_dir) if config.publisher_dir else None,
            )
            await serve(
                server,
                PostgresVirtualNodeRepository(database),
                stop,
                names=PostgresPublicationRepository(database),
            )

        asyncio.run(session(config.runtime_dir))
    except SourceError, OSError:
        raise SystemExit(1) from None
    finally:
        database.dispose()


class VirtualNodeKeeper:
    """Start and stop the session service beside the source supervisor.

    It never stops the service because of a database outage. The apps stay connected, and
    each source process decides what it still forwards.
    """

    def __init__(self, config: Config, database: Database, ready: Callable[[], bool]) -> None:
        self._config, self._database, self._ready = config, database, ready
        self._runtime = PostgresVirtualNodeRepository(database)
        self._names = PostgresPublicationRepository(database)
        self._process: BaseProcess | None = None
        self._failures = 0
        # A service that ended suddenly could not remove the addresses of its apps.
        self._cleared = False
        self._started_at = self._retry_at = 0.0
        self._thread: Thread | None = None

    def start(self, stop: Event) -> None:
        if self._config.fixture_mode or self._config.runtime_dir is None:
            return
        self._thread = Thread(
            target=self._run, args=(stop,), daemon=True, name="bunny-ui-virtual-nodes"
        )
        self._thread.start()

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self, stop: Event) -> None:
        try:
            while not stop.wait(PLAN_SECONDS):
                if self._ready():
                    try:
                        self.reconcile(wanted=bool(self._runtime.plan().nodes))
                    except SQLAlchemyError:
                        continue
                    except OSError, VirtualNodeError:
                        # A lack of memory or processes can pass. The keeper must outlive it.
                        self._delay(time.monotonic())
        finally:
            self._end()

    def reconcile(self, *, wanted: bool) -> None:
        now = time.monotonic()
        if self._process is not None and not self._process.is_alive():
            self._process.close()
            self._process = None
            self._cleared = False
            # A long healthy run ends an earlier series of failures.
            if now - self._started_at > 300:
                self._failures = 0
            self._delay(now)
        if self._process is None and not self._cleared:
            at = utc_now()
            self._runtime.report({}, at)
            self._names.report_ports({}, at)
            self._cleared = True
        if not wanted:
            self._end()
            self._failures, self._retry_at = 0, 0.0
        elif self._process is None and now >= self._retry_at:
            process = multiprocessing.get_context("spawn").Process(
                target=_service,
                args=(self._config, self._database.engine.url, self._database.current_schema()),
                daemon=True,
                name="bunny-ui-virtual-nodes",
            )
            process.start()
            self._process, self._started_at = process, now

    def _delay(self, now: float) -> None:
        self._failures += 1
        self._retry_at = now + min(MAX_RESTART_SECONDS, 2.0 ** min(self._failures, 6))

    def _end(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        self._cleared = False
        process.terminate()
        process.join(STOP_SECONDS)
        if process.is_alive():
            process.kill()
            process.join(STOP_SECONDS)
        process.close()
