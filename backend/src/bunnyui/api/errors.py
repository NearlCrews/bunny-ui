"""Stable problem responses that never echo credentials or request bodies."""

import logging

from bunnyui.domain.analysis import AnalysisError
from bunnyui.domain.auth import AuthError
from bunnyui.domain.command_routing import CommandError
from bunnyui.domain.identity import IdentityError
from bunnyui.domain.messages import MessageError
from bunnyui.domain.observations import IdempotencyConflict, InvalidCursor, NodeNotFound
from bunnyui.domain.pages import InvalidPageToken, PageEpochChanged
from bunnyui.domain.publications import PublicationError
from bunnyui.domain.rollups import UnsupportedRollupFilter
from bunnyui.domain.rule_definition import RuleError
from bunnyui.domain.secrets import SecretError
from bunnyui.domain.setting_forms import REASONS
from bunnyui.domain.sources import SourceError
from bunnyui.domain.updates import UpdateError
from bunnyui.domain.virtual_nodes import VirtualNodeError
from bunnyui.domain.web_name import WebNameError
from bunnyui.domain.workspace import (
    DetailHistoryExpired,
    InvalidWorkspaceFilter,
    WorkspaceQueryTooLarge,
)
from bunnyui.services.data_export import ExportTooLarge
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

logger = logging.getLogger(__name__)

DETAILS = {
    "broker_username_required": "Provide a username when supplying a broker password.",
    "radio_setup_unavailable": "Adding a radio is temporarily unavailable. Try again in a moment.",
    "radio_check_not_found": "This attempt has ended. Look for the radio again.",
    "radio_check_not_ready": "BunnyUI has not read this radio yet. Look for the radio again.",
    "bluetooth_code_not_expected": (
        "The radio no longer waits for this code. Connect again to see a new one."
    ),
    "invalid_bluetooth_code": "Enter the 6 digits that the radio shows.",
    "invalid_region": "Choose a region from the list.",
    "invalid_area": "Enter the area as the radios there use it, without spaces, +, or #.",
    "network_choice_required": "Choose which mesh this radio belongs to.",
    "invalid_proxy_broker": (
        "Enter the name of the MQTT server, and its port if it has one. Leave out the password "
        "and the path."
    ),
    "proxy_broker_required": "Enter the MQTT server of the radio first.",
    "no_command_radio_selected": (
        "This radio reaches you only over MQTT, and BunnyUI is not allowed to ask over MQTT yet. "
        "Allow it in the settings of your radio."
    ),
    "mqtt_configuration_unverified": "BunnyUI has not read the MQTT settings of your radio yet.",
    "radio_mqtt_disabled": "MQTT is turned off on your radio.",
    "mqtt_encryption_required": "Encryption for MQTT is turned off on your radio.",
    "radio_ignores_mqtt": "Your radio is set to ignore MQTT.",
    "mqtt_proxy_unavailable": "Your radio is not connected to its MQTT server now.",
    "radio_mqtt_network_unverified": (
        "BunnyUI cannot tell if your radio has an internet connection."
    ),
    "mqtt_channel_uplink_downlink_required": (
        "No channel of your radio both sends and receives over MQTT."
    ),
    "command_service_unavailable": "Requests to radios are temporarily unavailable.",
    "transmissions_paused": "Sending is paused. Turn it on before you send.",
    "no_verified_radio_session": "This radio is not connected now. Wait until it is.",
    "radio_transmit_disabled_or_unknown": (
        "Sending is turned off on this radio, or BunnyUI has not read that setting yet."
    ),
    "configured_hop_limit_unknown": "BunnyUI has not read the hop limit of this radio yet.",
    "radio_channels_unknown": "BunnyUI has not read the channels of this radio yet.",
    "radio_channel_disabled": "Choose a channel that is turned on in the radio.",
    "mqtt_command_path_unverified": "Your radio has no channel in common with this radio.",
    "meshcore_operation_unproven": "BunnyUI only listens to MeshCore radios.",
    "command_restore_epoch": (
        "BunnyUI was restored from a backup. Reload the page, then try again."
    ),
    "command_queue_full": "Too many requests wait for this radio. Wait, or cancel one.",
    "command_is_terminal": "This request is already finished.",
    "command_already_dispatched": (
        "The radio already has this request, so it is too late to cancel it."
    ),
    "source_not_command_radio": "Choose a radio that is connected to BunnyUI.",
    "command_target_not_found": "BunnyUI does not know this radio in this mesh.",
    "radio_identity_mismatch": "This connection now leads to another radio.",
    "source_ownership_lost": "Another session uses this radio now. Try again in a moment.",
    "different_network": "Choose a radio from the same mesh.",
    "command_expired": "This request was not sent in time.",
    "hop_limit_above_configured": (
        "The hop limit cannot be higher than the one set on your radio."
    ),
    "target_is_radio": "A radio cannot ask itself. Choose another radio.",
    "identity_service_unavailable": "Keys and linked IDs are temporarily unavailable.",
    "invalid_public_key": "This is not a public key. It has 44 characters and ends with =.",
    "invalid_node_public_key": "This is not a valid public key.",
    "invalid_identity_link": "Choose 2 to 32 different radios from one mesh.",
    "identity_native_key_mismatch": "This key does not fit the ID of this MeshCore radio.",
    "identity_already_linked": "One of these IDs is already linked. Unlink it first.",
    "identity_link_inactive": "These IDs are already unlinked.",
    "link_network_mismatch": "Linked IDs must belong to the same mesh.",
    "link_protocol_mismatch": "Linked IDs must be of the same kind, Meshtastic or MeshCore.",
    "invalid_link_member": "Choose radios that BunnyUI knows.",
    "invalid_link_group_size": "Choose 2 to 32 IDs to link.",
    "duplicate_link_member": "Choose each ID only once.",
    "detail_history_expired": (
        "The reports of part of this time are deleted. Use History, which keeps the totals."
    ),
    "history_service_unavailable": "Storage and history are temporarily unavailable.",
    "storage_admission_paused": (
        "Storage is full, so BunnyUI records nothing new. It continues when there is space."
    ),
    "invalid_page_cursor": "This list has changed. Load it again from the start.",
    "page_epoch_changed": "BunnyUI was restored from a backup. Load the list again from the start.",
    "statistics_dimension_unavailable": "These totals do not have that detail.",
    "invalid_statistics_range": (
        "Choose a positive range aligned to UTC hours or days, with at most 2,400 buckets."
    ),
    "export_too_large": "This file would be too large. Choose a shorter time.",
    "observation_receipt_unavailable": (
        "The collected record is unavailable. Check the processing health."
    ),
    "unsupported_receive_time": (
        "The record's receive time cannot be stored. Check the collector host clock."
    ),
    "invalid_meshcore_public_key": "Enter the radio's full, nonzero 64-character public key.",
    "invalid_meshcore_source_type": "Choose how the MeshCore radio is connected.",
    "invalid_meshcore_capabilities": (
        "The reported capabilities do not match this MeshCore source mode."
    ),
    "meshcore_network_id_limit": "Choose a MeshCore network ID with at most 46 characters.",
    "meshcore_repeater_bluetooth_unsupported": "Connect a repeater by USB or network.",
    "invalid_network_protocol": "Choose Meshtastic or MeshCore for this mesh.",
    "network_protocol_mismatch": (
        "Choose a mesh of the same kind as the connection, Meshtastic or MeshCore."
    ),
    "ingestion_protocol_mismatch": "The observation protocol does not match its source or network.",
    "invalid_meshcore_observation": (
        "The source supplied invalid MeshCore metadata. Check its adapter compatibility."
    ),
    "unsupported_observation_protocol": "The observation uses an unsupported protocol.",
    "unsupported_observation_version": (
        "This observation format is not supported by the current application version."
    ),
    "authentication_required": "Sign in to continue.",
    "invalid_credentials": "The username or password is incorrect.",
    "current_password_incorrect": "The current password is incorrect.",
    "permission_denied": "Your account or key is not allowed to do that.",
    "browser_session_required": (
        "Sign in through the browser to create an API credential or to change the password. "
        "An API credential cannot create another one."
    ),
    "origin_denied": "The request origin is not allowed.",
    "host_denied": "The request host is not allowed.",
    "rate_limited": "Too many requests. Wait before trying again.",
    "too_many_streams": "Too many live streams are open. Close one, or try again later.",
    "invalid_setup_token": "The setup token is incorrect.",
    "setup_complete": "This installation already has an owner.",
    "setup_required": "Create the owner account first.",
    "invalid_password_length": "Use a password between 12 and 256 characters.",
    "invalid_username": "Use 1 to 64 letters, numbers, periods, underscores, or hyphens.",
    "invalid_scopes": "Choose valid, distinct permissions.",
    "invalid_time_range": "Choose a positive time range of at most 31 days.",
    "invalid_baseline": "Choose an earlier period that ends before the later one starts.",
    "window_after_cutoff": "Choose a period that starts in the past.",
    "invalid_link": "Choose two different radios for a link.",
    "invalid_time_zone": "Choose a time zone name such as America/New_York or UTC.",
    "analysis_unavailable": "Mesh analysis is temporarily unavailable.",
    "invalid_question": "Enter a question of 1 to 1,000 characters.",
    "analysis_question_too_large": (
        "The question and what belongs to it are too long. "
        "Start a new thread, or choose fewer radios."
    ),
    "analysis_thread_not_found": "The question thread was not found.",
    "analysis_run_not_found": "The question was not found.",
    "analysis_thread_limit": "Delete an old question thread before starting another one.",
    "analysis_run_limit": "This thread has reached its question limit. Start a new thread.",
    "analysis_thread_changed": "This thread changed. Preview the question again.",
    "analysis_run_active": "Wait for the current question of this thread, or cancel it.",
    "analysis_preview_expired": "This preview is out of date. Preview the question again.",
    "too_many_analysis_runs": "Other questions are still running. Wait until one of them ends.",
    "provider_not_configured": "An administrator must set up AI first.",
    "analysis_disabled": "An administrator turned off questions to AI.",
    "provider_key_unusable": "The key for AI does not work. An administrator can check it.",
    "analysis_storage_limited": (
        "Storage is almost full, so BunnyUI cannot save new questions. "
        "You can still read earlier ones."
    ),
    "invalid_place": "Enter a latitude from -90 to 90 and a longitude from -180 to 180.",
    "invalid_site_name": "Enter a name of 1 to 60 characters.",
    "weather_site_exists": "Another place already has this name.",
    "weather_site_limit": "There can be 20 places. Delete one before you add another.",
    "weather_site_not_found": "This place does not exist.",
    "invalid_town": "Enter the name of a town, with 2 to 80 characters.",
    "town_lookup_limit": "Too many lookups. Try again later, or enter coordinates.",
    "town_lookup_rate_limited": (
        "Open-Meteo is limiting requests. Try again later, or enter coordinates."
    ),
    "town_lookup_unreachable": (
        "Open-Meteo could not be reached. Check the internet connection and try again, "
        "or enter coordinates."
    ),
    "town_lookup_failed": (
        "Open-Meteo gave no usable answer. Try again later, or enter coordinates."
    ),
    "analysis_budget_exhausted": ("The spending limit for this day or month is used up."),
    "analysis_budget_too_small": ("The spending limit for one question is too low for this one."),
    "outbound_filter_refused": (
        "The question was stopped because a name or an identifier could not be replaced. "
        "Write it in other words."
    ),
    "too_many_names": "The question covers too many radios. Choose fewer.",
    "too_much_evidence": "The question covers too many records. Choose a shorter period.",
    "unknown_model": "Choose a model from the list.",
    "invalid_provider_key": "Enter an OpenRouter key. It starts with sk-or-v1-.",
    "invalid_budget": (
        "Choose at least 0.01 USD for a question, no more for a question than for a day, "
        "and no more for a day than for a month, with at most 1,000 USD for a month."
    ),
    "invalid_expiry": "Choose an expiration time in the future.",
    "invalid_idempotency_key": "Provide a UUID in the Idempotency-Key header.",
    **{code: text for code, text in REASONS.items() if code.startswith("owner_")},
    "installation_restored": REASONS["installation_restored"],
    "owner_operation_started": "Only a queued radio operation can be canceled.",
    "owner_operation_not_found": "This radio operation is unavailable for this account.",
    "owner_name_unchanged": "Enter a different name.",
    "invalid_owner_name": (
        "Use a name with visible text and up to 24 UTF-8 bytes. Remove control characters."
    ),
    "invalid_meshcore_name": (
        "Use a name with visible text and up to 31 UTF-8 bytes. Remove control characters."
    ),
    "display_timeout_unchanged": "Choose a different timeout.",
    "modem_preset_unchanged": "Choose a different preset.",
    "invalid_modem_preset": "Choose one of the listed presets.",
    "owner_restart_unchanged": "Choose to restart the radio, or leave this page.",
    "owner_confirmation_required": "Type the last four characters of the radio's ID to confirm.",
    "invalid_display_timeout": (
        "Use 0 for the firmware's default, 1 to 2147483 seconds, or 4294967295 for always on."
    ),
    "owner_rate_limited": (
        "This radio has handled several recent operations. Try again in one minute."
    ),
    "owner_service_unavailable": "Radio management is unavailable.",
    "idempotency_conflict": "This request key was already used for a different action.",
    "invalid_cursor": "Provide a valid event cursor from a snapshot.",
    "not_found": "The requested resource was not found.",
    "invalid_request": "Something in this request is not valid. Check it, then try again.",
    "request_too_large": "The request body exceeds the size limit.",
    "request_timeout": "The request took too long to arrive. Try again.",
    "invalid_workspace_filter": (
        "Choose a supported workspace filter and known source, network, or node."
    ),
    "workspace_query_too_large": (
        "The dataset exceeds the query budget. Narrow the time range "
        "or reduce the configured replay dataset."
    ),
    "service_unavailable": "The service is temporarily unavailable.",
    "internal_error": "The request could not be completed.",
    "revision_conflict": "Someone else changed this in the meantime. Reload it before you save.",
    "secret_reentry_required": (
        "Enter credentials again when changing the broker address or TLS setting."
    ),
    # Source administration shared by every source kind.
    "source_service_unavailable": (
        "Source management is unavailable. Check the installation configuration."
    ),
    "fixture_source_active": "Use an empty collection profile before enabling a live source.",
    "secret_storage_unavailable": (
        "Protected secret storage is unavailable. Check the installation configuration."
    ),
    "secret_fingerprint_unavailable": (
        "Secrets cannot be saved because the secret fingerprint key is unavailable. "
        "Check the installation configuration."
    ),
    "invalid_revision": "Omit the revision when creating a source.",
    "revision_required": "Include the current revision when updating a source.",
    "invalid_identifier": "Choose a network ID returned by the network list.",
    "invalid_source_name": "Enter a source name of 1 to 120 printable characters.",
    "invalid_ingress_limit": "Choose an intake limit from 1 to 1,000 observations per second.",
    "source_disabled": "Enable this source before sending a command.",
    "source_not_found": "This connection does not exist.",
    "unknown_source_kind": "This source uses an unsupported collector type.",
    "source_limit": "BunnyUI allows no more connections. Change one that you have.",
    # Networks, channels, and nodes.
    "invalid_network_name": "Enter a name of 1 to 120 characters for the mesh.",
    "network_not_found": "This mesh does not exist.",
    "network_limit": "BunnyUI allows no more meshes.",
    "invalid_channel": (
        "Enter a channel name of 1 to 32 letters, numbers, spaces, periods, underscores, "
        "or hyphens, and choose a supported encryption mode."
    ),
    "invalid_channel_key": "Enter a supported base64 channel key.",
    "unencrypted_channel_needs_no_key": (
        "This key value means no encryption. An unencrypted channel does not need a saved key."
    ),
    "channel_not_found": "The channel was not found.",
    "channel_limit": "BunnyUI allows no more channel keys for this mesh.",
    "invalid_native_node": (
        "Enter a Meshtastic node ID with an exclamation mark and eight hexadecimal digits."
    ),
    "node_not_found": "This radio does not exist.",
    "node_data_not_found": "BunnyUI has no details about this radio.",
    "invalid_position": (
        "Enter a longitude from -180 to 180 and a latitude from -90 to 90. "
        "They cannot both be zero, because radios use 0, 0 for an unset position."
    ),
    # MQTT brokers.
    "invalid_broker_address": (
        "Enter the name or address of the server, and a port from 1 to 65535."
    ),
    "insecure_broker_not_confirmed": (
        "Turn encryption on, or confirm that this connection has none."
    ),
    "invalid_mqtt_topics": (
        "Enter 1 to 16 distinct topic filters without system topics, empty levels, "
        "or a wildcard as the whole filter."
    ),
    "invalid_broker_credentials": (
        "Enter a broker username of at most 256 bytes and a password of at most "
        "4,096 bytes, without line breaks."
    ),
    "source_check_pending": "BunnyUI is already checking this connection. Wait for the result.",
    "source_check_not_found": "This check has ended. Check the connection again.",
    # Direct radios.
    "invalid_transport": "Choose a serial, TCP, or Bluetooth connection.",
    "invalid_radio_endpoint": (
        "Enter a USB device that starts with /dev, a network name or address, or a Bluetooth "
        "address. The port and the speed must be supported."
    ),
    "invalid_radio_timeout": (
        "Choose 2 to 60 seconds for one operation, and 15 to 300 seconds for connecting. "
        "Connecting cannot have the shorter time."
    ),
    "radio_ownership_conflict": (
        "Another connection already uses this radio. Turn that one off first."
    ),
    # Collection work. Collectors use these codes, but every caller gets an accurate explanation.
    "source_superseded": "This connection was changed or turned off. Reload its settings.",
    "runtime_state_unavailable": (
        "The installation state is unavailable. Check that the database migration completed."
    ),
    "invalid_receipt_id": "Provide an observation receipt ID of 1 to 120 characters.",
    "ingestion_fenced": "Another collection session now owns this source.",
    "ingestion_restore_epoch": "This record was collected before the installation was restored.",
    "ingestion_origin_unknown": "The collection session for this record is unknown.",
    "observation_metadata_limit": "The observation metadata exceeds the size limit.",
    "gap_receipt_conflict": "This loss receipt was already recorded with different details.",
    "invalid_check_result": "The connection check reported an unsupported result.",
    # Rules. A code that concerns one field also returns the path of that field.
    "rule_service_unavailable": "Rules are temporarily unavailable.",
    "rule_not_found": "This rule does not exist. It may have been deleted.",
    "rule_version_not_found": "This version of the rule does not exist.",
    "rule_limit": "The installation already has 100 rules. Delete one before adding another.",
    "invalid_alert": "Choose which radios this alert covers, and what must happen.",
    "alert_radio_unknown": "BunnyUI no longer knows this radio. Choose another one.",
    "alert_needs_connection": "Connect a radio first. An alert needs something to watch.",
    "alerts_already_answered": "Someone already answered this. Use the switches instead.",
    "alert_needs_radio": "Messages can only be watched through a connected radio.",
    "rule_must_be_disabled": "Turn this rule off before you delete it.",
    "rule_not_active": "This rule is not running.",
    "rule_not_paused": "This rule is not paused.",
    "rule_not_valid": "Correct the problems in this rule first.",
    "invalid_rule_structure": "A part of this rule is missing or has the wrong type.",
    "invalid_rule_choice": "A part of this rule has an unsupported value.",
    "unknown_rule_field": "This rule has a field that this version does not support.",
    "unsupported_rule_version": "This rule uses an unsupported format version.",
    "rule_conditions_limit": "Use fewer conditions, or fewer levels of groups.",
    "rule_actions_limit": "Use fewer actions.",
    "invalid_source_budget": "Choose a radio airtime budget from 1 to 108 seconds an hour.",
    "invalid_network_budget": (
        "Choose an airtime budget for the mesh from 1 to 216 seconds an hour."
    ),
    "too_many_samples": "Preview at most 20 sample events at once.",
    "invalid_sample": "A sample event has an unsupported value.",
    "notice_not_found": "This notice does not exist.",
    "invalid_page_limit": "Choose a page size from 1 to 100.",
    # Virtual nodes.
    "virtual_node_service_unavailable": "Phone app connections are temporarily unavailable.",
    "virtual_node_not_found": (
        "This phone app connection does not exist. It may have been removed."
    ),
    "virtual_node_limit": (
        "BunnyUI supports 8 phone app connections. Remove one before adding another."
    ),
    "virtual_node_port_used": (
        "Another phone app connection uses this port. Choose a different port."
    ),
    "virtual_node_enabled": "Turn this phone app connection off before removing it.",
    "virtual_node_disabled": "Turn this phone app connection on first.",
    "virtual_node_needs_direct_radio": (
        "Choose a Meshtastic radio that BunnyUI connects to by USB, network, or Bluetooth."
    ),
    "remote_administration_unproven": (
        "Apps cannot change the settings of another radio through BunnyUI."
    ),
    "administration_not_allowed": "Settings changes from apps are not allowed now.",
    "invalid_virtual_node_name": "Use a name of 1 to 60 characters.",
    "invalid_virtual_node_port": "Choose a port from 1024 to 65535.",
    "invalid_session_limit": "Choose a limit of 1 to 16 connected apps.",
    "app_sending_off": "This phone app connection lets apps read, but not send.",
    "other_target": "This phone app connection reaches only one other radio.",
    "source_has_phone_app": (
        "A phone app connection uses this radio. Delete that one first, under Phone app."
    ),
    "virtual_node_published": "Delete the Tailscale name of this phone app connection first.",
    # Names on the tailnet.
    "publication_service_unavailable": "Tailscale names are temporarily unavailable.",
    "publication_not_found": "This name does not exist. It may have been deleted.",
    "publication_limit": "BunnyUI supports 16 Tailscale names. Delete one before adding another.",
    "publication_label_used": (
        "Another phone app connection uses this name. Choose a different name."
    ),
    "web_name_changed": (
        "BunnyUI is not connected to Tailscale, or another account approved it. Look at Other "
        "devices in the settings, then try again."
    ),
    "publication_retiring": "This name is already being deleted.",
    "other_name_retiring": (
        "The other name of this phone app connection is being deleted. Wait until it is gone."
    ),
    "virtual_node_already_published": (
        "This phone app connection already has a name. Change that name instead."
    ),
    "name_change_in_progress": "Finish or undo the current name change first.",
    "binding_review_required": (
        "This name now leads to another radio or belongs to another Tailscale account. Review it "
        "before you turn the name on."
    ),
    "replacement_unproven": (
        "No app has connected through the new name yet. Connect one first, or confirm that you "
        "want to delete the old name anyway."
    ),
    "invalid_publication_label": (
        "Use 1 to 40 lowercase letters, digits, and hyphens. Start and end with a letter or digit."
    ),
    "invalid_access_key": "Enter a Tailscale API access token. It starts with tskey-api-.",
    # Messages.
    "message_service_unavailable": "Messages are temporarily unavailable.",
    "conversation_not_found": "This conversation does not exist. It may have expired.",
    "messaging_not_available": "BunnyUI cannot send messages to this radio.",
    "message_not_found": "This message does not exist. It may have expired.",
    "storage_follows_network": (
        "Direct messages have one setting for the whole mesh. Change that one."
    ),
    "radio_channel_missing": "This radio does not have the channel. Choose another radio.",
    "radio_not_in_conversation": "Send from the radio that belongs to this conversation.",
    "direct_key_unknown": (
        "BunnyUI does not have the key of this radio yet, so others could read the message. "
        "Wait until it sends its key, or ask it for its name."
    ),
    "message_path_mqtt_only": (
        "This radio reaches you only over MQTT, and BunnyUI cannot send messages that way yet."
    ),
    "message_not_sent_yet": "Wait until this message is sent, then answer it.",
    "invalid_tapback": "Use up to 16 bytes on one line for a tapback.",
    "invalid_message_text": "Enter a message of 1 to 200 bytes, without control characters.",
    "identity_conflict": (
        "This radio showed two different keys, so the wrong person could read the message. "
        "Choose its key first."
    ),
    "decoding_job_not_found": "This decoding job does not exist. It may have expired.",
    "decoding_job_finished": "This job is finished. Start a new one for later packets.",
    "decoding_already_running": "A job already decodes packets with this channel key.",
    "channel_key_not_found": "This channel key does not exist.",
    "channel_key_changed": "The channel key changed after this job started. Start a new job.",
    "invalid_decoding_range": "Choose a start before now, and a range of up to 90 days.",
    "invalid_read_position": "Provide the sequence number of a message.",
    "invalid_search_query": (
        "Enter up to 8 search words of at most 120 characters without control characters, "
        "or choose a filter."
    ),
    "invalid_search_range": "Choose a start time before or equal to the end time.",
    # Updates.
    "updates_unavailable": "This BunnyUI does not look for updates.",
    "invalid_version": "Name a version with three numbers, such as 0.1.7.",
    "update_button_off": "The update button is not turned on. Use the command instead.",
    "update_button_silent": (
        "The update button did not answer, and nothing has changed. Use the command instead."
    ),
    "update_changed": "The newest version has changed. Look at it, and then try again.",
    "update_check_failed": (
        "BunnyUI could not ask GitHub for the newest version, so nothing has changed. "
        "Try again later."
    ),
    "update_radio_busy": (
        "A radio setting is being read or changed. Wait until that has finished, and try again."
    ),
    "update_running": (
        "An update or another command of the installer is running. Try again when it has finished."
    ),
    "update_wait": "The last update started less than 10 minutes ago. Wait, and then try again.",
    # The name of the web page on the tailnet.
    "web_name_not_ready": "The address in your Tailscale network is not ready yet.",
    "web_name_removing": "BunnyUI is still leaving Tailscale. Wait a moment, and try again.",
    "web_name_unavailable": "This BunnyUI was started without its Tailscale part.",
    "web_name_used": "A radio already uses this name. Choose a different name.",
    "search_timed_out": "Search took too long. Narrow your words or choose a shorter time range.",
}


class DefinitionRefused(Exception):
    """A rule structure that cannot be read. Unlike a ValueError, it keeps its public code."""

    def __init__(self, error: RuleError) -> None:
        self.error = error
        super().__init__(error.code)


def private_headers(request_id: str) -> dict[str, str]:
    return {
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "X-Frame-Options": "DENY",
        "Content-Security-Policy": (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "connect-src 'self' https://tiles.openfreemap.org; "
            "img-src 'self' data: https://tiles.openfreemap.org; "
            "worker-src 'self'; font-src 'self'; object-src 'none'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        ),
        "X-Request-ID": request_id,
    }


def problem(
    request: Request,
    status: int,
    code: str,
    *,
    errors: list[dict[str, str]] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    request_id: str = getattr(request.state, "request_id", "unavailable")
    # Log only values that this application chose. The request, its URL, and the exception
    # can carry credentials. An unlisted code could come from any of them.
    logger.log(
        logging.ERROR if status >= 500 else logging.WARNING,
        "request_failed",
        extra={
            "request_id": request_id,
            "status": status,
            "code": code if code in DETAILS else "unrecognized_code",
        },
    )
    return JSONResponse(
        {
            "status": status,
            "code": code,
            "detail": DETAILS.get(code, DETAILS["invalid_request"]),
            "request_id": request_id,
            "errors": errors or [],
        },
        status_code=status,
        media_type="application/problem+json",
        headers={**(headers or {}), **private_headers(request_id)},
    )


def rule_problem(request: Request, error: RuleError) -> JSONResponse:
    """Name the field of a refused rule. A path holds only names and indexes of ours."""
    code, _, path = error.code.partition(":")
    detail = DETAILS.get(code, DETAILS["invalid_request"])
    errors = [{"field": path, "message": detail}] if path else None
    return problem(request, error.status, code, errors=errors)


def install_handlers(app: FastAPI) -> None:
    @app.exception_handler(RuleError)
    async def rule_error(request: Request, error: RuleError) -> JSONResponse:
        return rule_problem(request, error)

    @app.exception_handler(DefinitionRefused)
    async def definition_refused(request: Request, error: DefinitionRefused) -> JSONResponse:
        return rule_problem(request, error.error)

    @app.exception_handler(CommandError)
    async def command_error(request: Request, error: CommandError) -> JSONResponse:
        return problem(request, error.status, error.code)

    @app.exception_handler(MessageError)
    async def message_error(request: Request, error: MessageError) -> JSONResponse:
        return problem(request, error.status, error.code)

    @app.exception_handler(VirtualNodeError)
    async def virtual_node_error(request: Request, error: VirtualNodeError) -> JSONResponse:
        return problem(request, error.status, error.code)

    @app.exception_handler(PublicationError)
    async def publication_error(request: Request, error: PublicationError) -> JSONResponse:
        return problem(request, error.status, error.code)

    @app.exception_handler(AnalysisError)
    async def analysis_error(request: Request, error: AnalysisError) -> JSONResponse:
        return problem(request, error.status, error.code)

    @app.exception_handler(UpdateError)
    async def update_error(request: Request, error: UpdateError) -> JSONResponse:
        return problem(request, error.status, error.code)

    @app.exception_handler(WebNameError)
    async def web_name_error(request: Request, error: WebNameError) -> JSONResponse:
        return problem(request, error.status, error.code)

    @app.exception_handler(IdentityError)
    async def identity_error(request: Request, error: IdentityError) -> JSONResponse:
        return problem(request, 422, error.code)

    @app.exception_handler(DetailHistoryExpired)
    async def detail_expired(request: Request, _error: DetailHistoryExpired) -> JSONResponse:
        return problem(request, 409, "detail_history_expired")

    @app.exception_handler(InvalidPageToken)
    async def page_token(request: Request, _error: InvalidPageToken) -> JSONResponse:
        return problem(request, 422, "invalid_page_cursor")

    @app.exception_handler(PageEpochChanged)
    async def page_epoch(request: Request, _error: PageEpochChanged) -> JSONResponse:
        return problem(request, 409, "page_epoch_changed")

    @app.exception_handler(UnsupportedRollupFilter)
    async def summary_filter(request: Request, _error: UnsupportedRollupFilter) -> JSONResponse:
        return problem(request, 422, "statistics_dimension_unavailable")

    @app.exception_handler(ExportTooLarge)
    async def export_limit(request: Request, _error: ExportTooLarge) -> JSONResponse:
        return problem(request, 413, "export_too_large")

    @app.exception_handler(SourceError)
    async def source_error(request: Request, error: SourceError) -> JSONResponse:
        return problem(request, error.status, error.code)

    @app.exception_handler(SecretError)
    async def secret_error(request: Request, _error: SecretError) -> JSONResponse:
        return problem(request, 503, "secret_storage_unavailable")

    @app.exception_handler(AuthError)
    async def auth_error(request: Request, error: AuthError) -> JSONResponse:
        headers = {"Retry-After": str(error.retry_after)} if error.retry_after else None
        return problem(request, error.status, error.code, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def validation(request: Request, error: RequestValidationError) -> JSONResponse:
        # Locations, inputs, and validator messages may contain user-supplied secrets.
        errors = [{"field": "request", "message": "A field is missing or invalid."}]
        return problem(request, 422, "invalid_request", errors=errors)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException) -> JSONResponse:
        return problem(
            request,
            error.status_code,
            "not_found" if error.status_code == 404 else "invalid_request",
            headers=dict(error.headers) if error.headers is not None else None,
        )

    @app.exception_handler(NodeNotFound)
    async def missing(request: Request, _error: NodeNotFound) -> JSONResponse:
        return problem(request, 404, "not_found")

    @app.exception_handler(IdempotencyConflict)
    async def conflict(request: Request, _error: IdempotencyConflict) -> JSONResponse:
        return problem(request, 409, "idempotency_conflict")

    @app.exception_handler(InvalidCursor)
    async def cursor(request: Request, _error: InvalidCursor) -> JSONResponse:
        return problem(request, 422, "invalid_cursor")

    @app.exception_handler(InvalidWorkspaceFilter)
    async def workspace_filter(request: Request, error: InvalidWorkspaceFilter) -> JSONResponse:
        return problem(
            request,
            422,
            "invalid_workspace_filter",
            errors=[
                {"field": error.field, "message": "Choose a supported workspace filter."},
            ],
        )

    @app.exception_handler(WorkspaceQueryTooLarge)
    async def query_too_large(request: Request, _error: WorkspaceQueryTooLarge) -> JSONResponse:
        return problem(request, 422, "workspace_query_too_large")

    @app.exception_handler(Exception)
    async def unexpected(request: Request, _error: Exception) -> JSONResponse:
        return problem(request, 503, "service_unavailable")
