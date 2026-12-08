import os
from typing import Iterator, Callable
import uuid
from pathlib import Path

import docker
import pytest
from pydantic import SecretStr
from starlette.testclient import TestClient
from mosaic_client import EPIXClient, GPASClient
from mosaic_client.epix import Source, IdentifierDomain, Domain as EPIXDomain
from mosaic_client.gpas import Domain as GPASDomain
from fable_client import BrokerClient, PPRLClient, FableError
from fable_model import (
    SessionCreationRequest,
    MatchConfig,
    SimilarityMeasure,
    SessionCreationResponse,
    SessionDeletionRequest,
)
from redis import Redis
from testcontainers.core.container import DockerContainer
from testcontainers.core.network import Network
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

from fable_resolver.config import Settings
from fable_resolver.dependencies import get_app_state
from fable_resolver.models import AppState
from fable_resolver.server import app
from fable_resolver.data_sources import MosaicDataSource
from tests.helpers import random_string, random_identity


@pytest.fixture(scope="session")
def use_testcontainers() -> bool:
    return bool(int(os.environ.get("PYTEST_USE_TESTCONTAINERS", "0")))


@pytest.fixture(scope="session")
def network() -> Iterator[Network]:
    with Network() as network:
        yield network


@pytest.fixture(scope="session")
def conftest_dir() -> Path:
    return Path(__file__).resolve().parent


@pytest.fixture(scope="session")
def mariadb_container(use_testcontainers, network, conftest_dir) -> Iterator[DockerContainer | None]:
    if not use_testcontainers:
        yield None
        return

    container = (
        DockerContainer("mariadb:11.8")
        .with_network(network)
        .with_network_aliases("mariadb")
        .with_env("MARIADB_ROOT_PASSWORD", "root")
        .with_env("TZ", "Europe/Berlin")
        .with_name("epix-mariadb")
        .with_command(["--max_allowed_packet=20M", "--default-time-zone=Europe/Berlin", "--innodb_buffer_pool_size=2G"])
        .with_volume_mapping(
            conftest_dir / "docker" / "epix" / "mariadb-sqls",
            "/docker-entrypoint-initdb.d",
            mode="ro",
        )
    )

    with container:
        yield container


@pytest.fixture(scope="session")
def epix_container(use_testcontainers, network, mariadb_container) -> Iterator[DockerContainer | None]:
    if not use_testcontainers:
        yield None
        return

    container = (
        DockerContainer("mosaicgreifswald/epix:2026.1.1")
        .waiting_for(LogMessageWaitStrategy("all processes started"))
        .with_exposed_ports(8080)
        .with_network(network)
        .with_network_aliases("epix-wildfly")
        .with_name("epix-wildfly")
        .with_env("TTP_DB_DBMS", "mariadb")
        .with_env("WF_WAIT_FOR_PORTS", "mariadb:3306:120")
        .with_env(
            "WF_HEALTHCHECK_URLS",
            "\n".join(["http://localhost:8080", "http://localhost:8080/epix-rest/health/state"]),  # noqa: FLY002
        )
    )

    with container:
        yield container


@pytest.fixture(scope="session")
def epix_wsdl_url(use_testcontainers, epix_container) -> str:
    if use_testcontainers and isinstance(epix_container, DockerContainer):
        host = epix_container.get_container_host_ip()
        port = epix_container.get_exposed_port(8080)
        return f"http://{host}:{port}/epix/epixService?wsdl"

    return os.environ["DATA_PROVIDER__EPIX_WSDL_URL"]


@pytest.fixture(scope="session")
def epix_management_wsdl_url(use_testcontainers, epix_container) -> str:
    if use_testcontainers and isinstance(epix_container, DockerContainer):
        host = epix_container.get_container_host_ip()
        port = epix_container.get_exposed_port(8080)
        return f"http://{host}:{port}/epix/epixManagementService?wsdl"

    return os.environ["DATA_PROVIDER__EPIX_MANAGEMENT_WSDL_URL"]


@pytest.fixture(scope="session")
def postgres_container(use_testcontainers, network, conftest_dir) -> Iterator[DockerContainer | None]:
    if not use_testcontainers:
        yield None
        return

    container = (
        DockerContainer("postgres:17.11")
        .with_network(network)
        .with_network_aliases("postgresql")
        .with_env("POSTGRES_PASSWORD", "root")
        .with_env("TZ", "Europe/Berlin")
        .with_name("gpas-postgres")
        .with_command(["-cmax_connections=100", "-cshared_buffers=512MB", "-ceffective_cache_size=5GB"])
        .with_volume_mapping(
            conftest_dir / "docker" / "gpas" / "postgres-sqls",
            "/docker-entrypoint-initdb.d",
            mode="ro",
        )
    )

    with container:
        yield container


@pytest.fixture(scope="session")
def gpas_container(use_testcontainers, network, postgres_container) -> Iterator[DockerContainer | None]:
    if not use_testcontainers:
        yield None
        return

    container = (
        DockerContainer("mosaicgreifswald/gpas:2026.1.1")
        .waiting_for(LogMessageWaitStrategy("all processes started"))
        .with_exposed_ports(8080)
        .with_network(network)
        .with_network_aliases("gpas-wildfly")
        .with_name("gpas-wildfly")
        .with_env("TTP_DB_DBMS", "postgresql")
        .with_env("WF_WAIT_FOR_PORTS", "postgresql:5432:120")
        .with_env(
            "WF_HEALTHCHECK_URLS",
            "\n".join(["http://localhost:8080", "http://localhost:8080/gpas-rest/health/state"]),  # noqa: FLY002
        )
    )

    with container:
        yield container


@pytest.fixture(scope="session")
def gpas_wsdl_url(use_testcontainers, gpas_container) -> str:
    if use_testcontainers and isinstance(gpas_container, DockerContainer):
        host = gpas_container.get_container_host_ip()
        port = gpas_container.get_exposed_port(8080)
        return f"http://{host}:{port}/gpas/gpasService?wsdl"

    return os.environ["DATA_PROVIDER__GPAS_WSDL_URL"]


@pytest.fixture(scope="session")
def gpas_domain_wsdl_url(use_testcontainers, gpas_container) -> str:
    if use_testcontainers and isinstance(gpas_container, DockerContainer):
        host = gpas_container.get_container_host_ip()
        port = gpas_container.get_exposed_port(8080)
        return f"http://{host}:{port}/gpas/DomainService?wsdl"

    return os.environ["DATA_PROVIDER__GPAS_DOMAIN_WSDL_URL"]


@pytest.fixture(scope="session")
def pprl_service_network_alias() -> str:
    return "pprl-service"


@pytest.fixture(scope="session")
def pprl_service_url(use_testcontainers, network, pprl_service_network_alias) -> Iterator[str]:
    if not use_testcontainers:
        yield os.environ["PPRL_SERVICE_BASE_URL"]
        return

    pprl_service_tag = os.environ.get("PYTEST_PPRL_SERVICE_VERSION", "latest")
    image = f"ghcr.io/ul-mds/fable-pprl-service:{pprl_service_tag}"

    if pprl_service_tag == "latest":
        docker.from_env().images.pull(image)

    container = (
        DockerContainer(image)
        .with_exposed_ports(8080)
        .waiting_for(LogMessageWaitStrategy("Application startup complete"))
        .with_env("ROLE", "both")
        .with_network(network)
        .with_network_aliases(pprl_service_network_alias)
    )

    with container:
        yield f"http://{container.get_container_host_ip()}:{container.get_exposed_port(8080)}"


@pytest.fixture(scope="session")
def pprl_service_internal_url(use_testcontainers, pprl_service_network_alias, pprl_service_url) -> str:
    return f"http://{pprl_service_network_alias}:8080" if use_testcontainers else pprl_service_url


@pytest.fixture(scope="session")
def neo4j_internal_url(use_testcontainers, network) -> Iterator[str | None]:
    if use_testcontainers:
        network_alias = "neo4j"

        container = (
            DockerContainer("neo4j:5.26.27-community")
            .with_env("NEO4J_AUTH", "none")
            .with_network(network)
            .with_network_aliases(network_alias)
            .waiting_for(LogMessageWaitStrategy("Started."))
            .with_exposed_ports(7687)
        )

        with container:
            yield f"bolt://{network_alias}:7687"
    else:
        yield None


@pytest.fixture(scope="session")
def rabbitmq_internal_url(use_testcontainers, network) -> Iterator[str | None]:
    if use_testcontainers:
        network_alias = "rabbitmq"

        container = (
            DockerContainer("rabbitmq:3.13.7")
            .with_network(network)
            .with_network_aliases(network_alias)
            .waiting_for(LogMessageWaitStrategy("Server startup complete"))
            .with_exposed_ports(5672)
        )

        with container:
            yield f"amqp://guest:guest@{network_alias}:5672//"
    else:
        yield None


@pytest.fixture(scope="session")
def redis_network_alias() -> str:
    return "redis"


@pytest.fixture(scope="session")
def redis_url(use_testcontainers, network, redis_network_alias) -> Iterator[str]:
    if use_testcontainers:
        container = (
            DockerContainer("redis:8.6.4")
            .with_network(network)
            .with_network_aliases(redis_network_alias)
            .waiting_for(LogMessageWaitStrategy("Ready to accept connections"))
            .with_exposed_ports(6379)
        )

        with container:
            yield f"redis://{container.get_container_host_ip()}:{container.get_exposed_port(6379)}/0"
    else:
        yield os.environ["REDIS__URL"]


@pytest.fixture(scope="session")
def redis_internal_url(use_testcontainers, redis_url, redis_network_alias) -> str:
    return f"redis://{redis_network_alias}:6379/0" if use_testcontainers else redis_url


@pytest.fixture(scope="session")
def broker_worker_container(
    use_testcontainers,
    network,
    rabbitmq_internal_url,
    redis_internal_url,
    neo4j_internal_url,
    pprl_service_internal_url,
) -> Iterator[DockerContainer | None]:
    if not use_testcontainers:
        yield None
        return

    assert rabbitmq_internal_url is not None
    assert neo4j_internal_url is not None

    broker_service_tag = os.environ.get("PYTEST_BROKER_SERVICE_VERSION", "latest")
    image = f"ghcr.io/ul-mds/fable-broker:{broker_service_tag}"

    if broker_service_tag == "latest":
        docker.from_env().images.pull(image)

    container = (
        DockerContainer(image)
        .with_network(network)
        .with_network_aliases("broker-worker")
        .waiting_for(LogMessageWaitStrategy(r"celery@\S+ ready."))
        .with_command(["celery", "-A", "fable_broker.worker.celery", "worker", "--loglevel", "INFO"])
        .with_env("AMQP_URL", rabbitmq_internal_url)
        .with_env("REDIS__URL", redis_internal_url)
        .with_env("NEO4J_URL", neo4j_internal_url)
        .with_env("PPRL_SERVICE_BASE_URL", pprl_service_internal_url)
    )

    with container:
        yield container


@pytest.fixture(scope="session")
def broker_service_url(
    use_testcontainers,
    network,
    rabbitmq_internal_url,
    redis_internal_url,
    neo4j_internal_url,
    pprl_service_internal_url,
    broker_worker_container,
) -> Iterator[str]:
    if not use_testcontainers:
        yield os.environ["BROKER_SERVICE_BASE_URL"]
        return

    assert rabbitmq_internal_url is not None
    assert neo4j_internal_url is not None

    broker_service_tag = os.environ.get("PYTEST_BROKER_SERVICE_VERSION", "latest")
    image = f"ghcr.io/ul-mds/fable-broker:{broker_service_tag}"

    if broker_service_tag == "latest":
        docker.from_env().images.pull(image)

    container = (
        DockerContainer(image)
        .with_command(
            [
                "uvicorn",
                "fable_broker.server:app",
                "--host",
                "0.0.0.0",
                "--port",
                "8080",
                "--workers",
                "1",
                "--log-config",
                "config/logging.yaml",
            ]
        )
        .with_exposed_ports(8080)
        .with_env("AMQP_URL", rabbitmq_internal_url)
        .with_env("REDIS__URL", redis_internal_url)
        .with_env("NEO4J_URL", neo4j_internal_url)
        .with_env("PPRL_SERVICE_BASE_URL", pprl_service_internal_url)
        .with_env("REDIS__CLEANUP_INTERVAL", "2")
        .with_network(network)
        .with_network_aliases("broker-api")
        .waiting_for(LogMessageWaitStrategy("Application startup complete"))
    )

    with container:
        try:
            yield f"http://{container.get_container_host_ip()}:{container.get_exposed_port(8080)}"
        finally:
            # For debugging purposes.
            out, err = container.get_logs()
            print(out.decode(), err.decode())


@pytest.fixture(scope="session")
def settings_params(
    broker_service_url,
    pprl_service_url,
    redis_url,
    epix_wsdl_url,
    epix_management_wsdl_url,
    gpas_wsdl_url,
    gpas_domain_wsdl_url,
) -> dict:
    return dict(
        pprl_service_base_url=pprl_service_url,
        broker_service_base_url=broker_service_url,
        redis={
            "url": redis_url,
        },
        data_provider={
            "epix_wsdl_url": epix_wsdl_url,
            "epix_management_wsdl_url": epix_management_wsdl_url,
            "gpas_wsdl_url": gpas_wsdl_url,
            "gpas_domain_wsdl_url": gpas_domain_wsdl_url,
        },
    )


@pytest.fixture(scope="session")
def settings(
    broker_service_url,
    pprl_service_url,
    redis_url,
    epix_wsdl_url,
    epix_management_wsdl_url,
    gpas_wsdl_url,
    gpas_domain_wsdl_url,
    settings_params,
) -> Settings:
    return Settings(**settings_params)


@pytest.fixture(scope="session")
def gpas_client(gpas_wsdl_url, gpas_domain_wsdl_url) -> GPASClient:
    return GPASClient(gpas_wsdl_url, gpas_domain_wsdl_url)


@pytest.fixture(scope="session")
def epix_client(epix_wsdl_url, epix_management_wsdl_url) -> EPIXClient:
    return EPIXClient(epix_wsdl_url, epix_management_wsdl_url)


@pytest.fixture(scope="session")
def pprl_client(pprl_service_url) -> Iterator[PPRLClient]:
    client = PPRLClient(base_url=pprl_service_url)

    yield client

    client.close()


@pytest.fixture(scope="session")
def broker_client(broker_service_url) -> Iterator[BrokerClient]:
    client = BrokerClient(base_url=broker_service_url)

    yield client

    client.close()


def _remove_test_keys_from_redis(redis_client: Redis, settings: Settings):
    keys = list(redis_client.scan_iter(match=f"{settings.redis.key_prefix}*"))
    if len(keys) != 0:
        redis_client.unlink(*keys)


@pytest.fixture(scope="session")
def redis_client(redis_url, settings) -> Iterator[Redis]:
    client = Redis.from_url(redis_url, decode_responses=True)
    _remove_test_keys_from_redis(client, settings)

    yield client

    _remove_test_keys_from_redis(client, settings)
    client.close()


@pytest.fixture()
def match_session_factory(broker_client) -> Iterator[Callable[[int], SessionCreationResponse]]:
    responses = []

    def _create(expires_in: int):
        r = broker_client.create_session(
            request=SessionCreationRequest(
                session=SecretStr(str(uuid.uuid4())),
                match_config=MatchConfig(
                    measures=[SimilarityMeasure.jaccard],
                    thresholds=[0.8],
                ),
                expires_in=expires_in,
            )
        )

        responses.append(r)

        return r

    yield _create

    try:
        for r in responses:
            broker_client.delete_session(
                request=SessionDeletionRequest(
                    session=r.session,
                    token=r.token,
                )
            )
    except FableError:  # In case the session was already cleaned up by the Broker.
        pass


@pytest.fixture()
def match_session(match_session_factory) -> SessionCreationResponse:
    return match_session_factory(3_600)


@pytest.fixture(scope="session")
def epix_source(epix_client) -> Iterator[str]:
    name = random_string()
    epix_client.add_source(source=Source(name=name))

    yield name

    epix_client.delete_source(source_name=name)


@pytest.fixture(scope="session")
def epix_identifier_domain(epix_client) -> Iterator[str]:
    name = random_string()
    epix_client.add_identifier_domain(identifier_domain=IdentifierDomain(name=name, label=name))

    yield name

    epix_client.delete_identifier_domain(identifier_domain_name=name)


@pytest.fixture(scope="session")
def domain_name_factory(epix_client, gpas_client, epix_source, epix_identifier_domain) -> Iterator[Callable[[], str]]:
    _names = []

    def _factory() -> str:
        name = random_string()
        epix_client.add_domain(
            domain=EPIXDomain(
                name=name,
                label=name,
                mpi_domain=epix_client.get_identifier_domain(identifier_domain_name=epix_identifier_domain),
                safe_source=epix_client.get_source(source_name=epix_source),
            ),
        )
        gpas_client.add_domain(domain=GPASDomain(name=name, label=name))

        _names.append(name)

        return name

    yield _factory

    for n in _names:
        epix_client.delete_domain(domain_name=n, force=True)
        gpas_client.delete_domain(domain_name=n)


@pytest.fixture(scope="session")
def domain_name(domain_name_factory) -> str:
    return domain_name_factory()


@pytest.fixture(scope="session")
def mpi(epix_client, domain_name, epix_source) -> str:
    response = epix_client.request_mpi(domain_name=domain_name, source_name=epix_source, identity=random_identity())
    return response.person.mpi()


@pytest.fixture(scope="session")
def pseudonym(gpas_client, domain_name, mpi) -> str:
    pseudonym = gpas_client.get_or_create_pseudonyms_for(domain_name=domain_name, value=mpi)
    return pseudonym.pseudonym


@pytest.fixture(scope="session")
def mosaic_data_source(settings) -> Iterator[MosaicDataSource]:
    source = MosaicDataSource(settings=settings)

    yield source

    source.close()


@pytest.fixture(scope="session")
def test_client(settings, pprl_client, broker_client, mosaic_data_source, redis_client) -> TestClient:
    def override_app_state():
        return AppState(
            settings=settings,
            broker_client=broker_client,
            pprl_client=pprl_client,
            data_source=mosaic_data_source,
            redis_client=redis_client,
        )

    app.dependency_overrides[get_app_state] = override_app_state

    return TestClient(app)
