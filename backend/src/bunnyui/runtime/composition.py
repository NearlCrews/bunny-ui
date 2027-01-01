"""The only module that wires concrete authentication, storage, and plugins."""

import base64
from dataclasses import dataclass, field

from bunnyui.domain.auth import ALL_PERMISSIONS
from bunnyui.ports.plugins import ObservationAdapter
from bunnyui.runtime.config import Config, ConfigError, read_secret_file
from bunnyui.runtime.finder_link import SocketFinder
from bunnyui.runtime.github_releases import GitHubReleases
from bunnyui.runtime.open_meteo import OpenMeteoTowns
from bunnyui.runtime.qr_code import draw_qr_code
from bunnyui.runtime.source_providers import SourceProviderRegistry, default_source_providers
from bunnyui.runtime.text_patterns import Re2Patterns
from bunnyui.runtime.updater_link import HostUpdater
from bunnyui.security.passwords import Argon2Passwords
from bunnyui.security.secret_fingerprints import HmacSecretFingerprinter
from bunnyui.security.secrets import HpkeSecretSealer
from bunnyui.services.analysis_runs import QuestionService
from bunnyui.services.analysis_settings import AnalysisSettingsService
from bunnyui.services.analytics import AnalyticsService
from bunnyui.services.auth import AuthService
from bunnyui.services.commands import CommandService
from bunnyui.services.decoding import DecodingService
from bunnyui.services.fleet import FleetService
from bunnyui.services.history import HistoryService
from bunnyui.services.identities import IdentityService
from bunnyui.services.messages import MessageService
from bunnyui.services.movements import MovementService
from bunnyui.services.observations import ObservationService
from bunnyui.services.owner_management import OwnerService
from bunnyui.services.plugins import PluginLoader
from bunnyui.services.publications import PublicationService
from bunnyui.services.radio_setup import RadioSetupService
from bunnyui.services.rules import RuleService
from bunnyui.services.sources import SourceService
from bunnyui.services.updates import UpdateService
from bunnyui.services.virtual_nodes import VirtualNodeService
from bunnyui.services.weather import WeatherService
from bunnyui.services.web_name import WebNameService
from bunnyui.services.workspace_pages import WorkspacePageService
from bunnyui.storage.analysis_runs import PostgresAnalysisRepository
from bunnyui.storage.analytics import PostgresAnalyticsRepository
from bunnyui.storage.auth import PostgresAuthRepository
from bunnyui.storage.command_routes import PostgresCommandRoutes
from bunnyui.storage.commands import PostgresCommandRepository
from bunnyui.storage.database import Database
from bunnyui.storage.decoding import PostgresDecodingRepository
from bunnyui.storage.fleet import PostgresFleetRepository
from bunnyui.storage.history import PostgresHistoryRepository
from bunnyui.storage.identities import PostgresIdentityRepository
from bunnyui.storage.messages import PostgresMessageRepository
from bunnyui.storage.movements import PostgresMovementRepository
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.owner_management import PostgresOwnerManagement
from bunnyui.storage.publications import PostgresPublicationRepository
from bunnyui.storage.radio_setup import PostgresRadioSetup
from bunnyui.storage.rules import PostgresRuleRepository
from bunnyui.storage.sources import PostgresSourceRepository
from bunnyui.storage.updates import PostgresUpdateRepository
from bunnyui.storage.virtual_nodes import PostgresVirtualNodeRepository
from bunnyui.storage.weather import PostgresWeatherRepository
from bunnyui.storage.web_name import PostgresWebNameRepository
from bunnyui.storage.workspace_pages import PostgresWorkspacePageRepository
from bunnyui_fixture import FixtureAdapter
from bunnyui_fixture.weather import AuthoredTowns


@dataclass(frozen=True)
class Services:
    database: Database
    auth: AuthService
    observations: ObservationService
    plugins: PluginLoader
    adapters: tuple[ObservationAdapter, ...]
    work: PostgresObservationRepository
    sources: SourceService
    config: Config
    history: HistoryService
    owner_management: OwnerService
    fleet: FleetService
    workspace_pages: WorkspacePageService
    identities: IdentityService
    commands: CommandService
    rules: RuleService
    virtual_nodes: VirtualNodeService
    messages: MessageService
    decoding: DecodingService
    publications: PublicationService
    analytics: AnalyticsService
    questions: QuestionService
    analysis_settings: AnalysisSettingsService
    weather: WeatherService
    movements: MovementService
    radio_setup: RadioSetupService
    updates: UpdateService
    web_name: WebNameService
    source_providers: SourceProviderRegistry = field(default_factory=default_source_providers)


def compose(config: Config, database: Database) -> Services:
    work = PostgresObservationRepository(database)
    plugins = PluginLoader({"bunnyui.fixture": FixtureAdapter})
    adapters = plugins.load(["bunnyui.fixture"] if config.fixture_mode else [], ALL_PERMISSIONS)
    source_providers = default_source_providers()
    for manifest in source_providers.manifests():
        plugins.register_provider(manifest, ALL_PERMISSIONS)
    sealer = (
        HpkeSecretSealer(
            config.master_key_id,
            base64.b64decode(read_secret_file(config.master_public_key_file), validate=True),
        )
        if config.master_public_key_file
        else None
    )
    fingerprinter = None
    if config.secret_fingerprint_key_file is not None:
        try:
            fingerprinter = HmacSecretFingerprinter(
                base64.b64decode(
                    read_secret_file(config.secret_fingerprint_key_file, maximum_bytes=128),
                    validate=True,
                )
            )
        except ValueError:
            raise ConfigError("secret fingerprint key file is invalid") from None
    commands = PostgresCommandRepository(database)
    auth = AuthService(PostgresAuthRepository(database), Argon2Passwords(), config.setup_digest)
    analytics = AnalyticsService(PostgresAnalyticsRepository(database))
    analysis = PostgresAnalysisRepository(database)
    sources = SourceService(PostgresSourceRepository(database), sealer, fingerprinter)
    return Services(
        database=database,
        auth=auth,
        observations=ObservationService(work),
        plugins=plugins,
        adapters=adapters,
        work=work,
        sources=sources,
        config=config,
        history=HistoryService(PostgresHistoryRepository(database)),
        owner_management=OwnerService(PostgresOwnerManagement(database, config.tested_radios)),
        fleet=FleetService(PostgresFleetRepository(database)),
        workspace_pages=WorkspacePageService(PostgresWorkspacePageRepository(database)),
        identities=IdentityService(PostgresIdentityRepository(database)),
        commands=CommandService(commands, PostgresCommandRoutes(database)),
        rules=RuleService(PostgresRuleRepository(database), Re2Patterns()),
        virtual_nodes=VirtualNodeService(PostgresVirtualNodeRepository(database)),
        messages=MessageService(PostgresMessageRepository(database), commands),
        decoding=DecodingService(PostgresDecodingRepository(database)),
        publications=PublicationService(
            PostgresPublicationRepository(database), sealer, fingerprinter
        ),
        analytics=analytics,
        questions=QuestionService(analysis, analytics, auth),
        analysis_settings=AnalysisSettingsService(analysis, sealer, fingerprinter),
        # The authored replay finds its own towns, and contacts nobody.
        weather=WeatherService(
            PostgresWeatherRepository(database),
            AuthoredTowns() if config.fixture_mode else OpenMeteoTowns(),
        ),
        movements=MovementService(PostgresMovementRepository(database)),
        radio_setup=RadioSetupService(
            PostgresRadioSetup(database),
            sources,
            sealer,
            SocketFinder(config.finder_dir) if config.finder_dir is not None else None,
        ),
        # The authored replay has nothing to update, and contacts nobody.
        updates=UpdateService(
            PostgresUpdateRepository(database),
            None if config.fixture_mode else GitHubReleases(),
            local_build=config.local_build,
            command=config.update_command,
            updater=HostUpdater(config.updater_dir) if config.updater_dir is not None else None,
            log=config.update_log,
        ),
        web_name=WebNameService(
            PostgresWebNameRepository(database),
            draw_qr_code,
            available=config.web_dir is not None,
        ),
        source_providers=source_providers,
    )
