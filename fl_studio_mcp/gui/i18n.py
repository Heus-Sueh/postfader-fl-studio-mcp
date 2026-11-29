"""Bilingual (pt-BR / en) catalog, locale detection, and settings persistence."""

from __future__ import annotations

import ctypes
import json
import locale
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Literal


Language = Literal["pt-BR", "en"]
SUPPORTED_LANGUAGES: tuple[Language, ...] = ("pt-BR", "en")

TRANSLATIONS: dict[Language, dict[str, str]] = {
    "pt-BR": {
        "app.title": "PostFader",
        "app.subtitle": "Central de Configuração e Manutenção para FL Studio",
        "app.readonly_badge": "Somente leitura por padrão",
        "app.version_pill": "v{version}",
        "common.back": "Voltar",
        "common.next": "Avançar",
        "common.cancel": "Cancelar",
        "common.close": "Fechar",
        "common.refresh": "Atualizar",
        "common.copy": "Copiar",
        "common.copied": "Copiado para a área de transferência",
        "common.language": "Idioma",
        "common.lang_pt_br": "Português (Brasil)",
        "common.lang_en": "English",
        "wizard.title": "Assistente de Configuração do PostFader",
        "wizard.step_indicator": "Etapa {current} de {total}",
        "wizard.step1.title": "1. Pasta de Dados do FL Studio",
        "wizard.step1.desc": "Selecione a pasta de dados do usuário do FL Studio (onde fica Settings\\Hardware).",
        "wizard.step1.browse": "Procurar...",
        "wizard.step1.browse_title": "Selecionar pasta de dados do FL Studio",
        "wizard.step1.path_placeholder": "Caminho para Documents\\Image-Line\\FL Studio",
        "wizard.step1.fl_running_warning": "O FL Studio está em execução (PID(s): {pids}). Feche o FL Studio antes de instalar ou atualizar a bridge.",
        "wizard.step1.fl_closed_ok": "Nenhum processo do FL Studio em execução no momento.",
        "wizard.step1.recheck": "Re-verificar",
        "wizard.step1.hardware_ok": "Pasta Settings\\Hardware encontrada.",
        "wizard.step1.hardware_missing": "Pasta Settings\\Hardware não encontrada. Abra o FL Studio uma vez, feche-o e clique em Re-verificar.",
        "wizard.step1.path_invalid": "Informe um caminho absoluto para a pasta de dados do FL Studio.",
        "wizard.step2.title": "2. Porta MIDI Virtual",
        "wizard.step2.desc": "Escolha uma porta MIDI bidirecional já existente no Windows (ex.: criada no loopMIDI).",
        "wizard.step2.port_label": "Porta MIDI bidirecional:",
        "wizard.step2.rescan": "Re-escanear portas",
        "wizard.step2.scanning": "Escaneando portas MIDI...",
        "wizard.step2.probe_error": "Falha ao listar portas MIDI: {error}",
        "wizard.step2.empty_title": "Nenhuma porta MIDI bidirecional encontrada",
        "wizard.step2.empty_desc": "O PostFader não instala drivers MIDI. Instale o loopMIDI, crie uma porta virtual e clique em Re-escanear portas.",
        "wizard.step2.open_loopmidi": "Abrir página do loopMIDI",
        "wizard.step3.title": "3. Instalar Universal Bridge",
        "wizard.step3.desc": "Instale o script device_UniversalBridge.py na pasta Hardware do FL Studio.",
        "wizard.step3.target_label": "Arquivo de destino:",
        "wizard.step3.install_btn": "Instalar / Atualizar Bridge",
        "wizard.step3.pill_install": "Instalar",
        "wizard.step3.pill_update": "Atualizar com backup",
        "wizard.step3.pill_current": "Atualizada",
        "wizard.step3.pill_blocked": "Bloqueada",
        "wizard.step3.status_install": "Pronto para instalar em {target}",
        "wizard.step3.status_update": "Atualização disponível (backup automático) em {target}",
        "wizard.step3.status_current": "Universal Bridge já está atualizada em {target}",
        "wizard.step3.status_blocked": "Pasta Hardware ausente em {target}",
        "wizard.step3.deploying": "Instalando Universal Bridge...",
        "wizard.step3.deploy_success": "Universal Bridge instalada com sucesso em {target}.",
        "wizard.step3.deploy_unchanged": "Universal Bridge já estava atualizada em {target}.",
        "wizard.step3.deploy_backup": "Backup salvo em: {path}",
        "wizard.step3.deploy_error": "Não foi possível instalar a bridge: {error}",
        "wizard.step4.title": "4. Conectar Clientes de IA",
        "wizard.step4.desc": "Selecione os clientes MCP detectados para registrar o servidor somente leitura com backup automático.",
        "wizard.step4.no_midi_port": "Selecione uma porta MIDI na Etapa 2 para gerar a configuração dos clientes.",
        "wizard.step4.preview_toggle": "Ver exatamente o que será alterado",
        "wizard.step4.preview_hide": "Ocultar alterações planejadas",
        "wizard.step4.apply_btn": "Aplicar selecionados",
        "wizard.step4.applying": "Aplicando registro aos clientes selecionados...",
        "wizard.step4.apply_done": "Registro aplicado: {summary}",
        "wizard.step4.apply_error": "Falha ao registrar clientes: {error}",
        "wizard.step4.none_selected": "Selecione pelo menos um cliente para aplicar.",
        "wizard.step4.other_client_btn": "Outro cliente (Copiar configuração)",
        "wizard.step4.config_copied": "Configuração JSON (claude-json) copiada para a área de transferência.",
        "wizard.step4.copy_snippet": "Copiar snippet",
        "wizard.step5.title": "5. Configurar no FL Studio e Testar",
        "wizard.step5.desc": "No FL Studio, abra Options > MIDI settings, habilite a porta selecionada em Input (tipo 'Universal Bridge') e Output com o mesmo Port number e recarregue o script.",
        "wizard.step5.checklist_1": "1. No FL Studio, abra Options > MIDI settings.",
        "wizard.step5.checklist_2": "2. Em Input, selecione a porta \"{port}\", marque Enable e escolha Controller type 'Universal Bridge' com um Port number (ex.: 10).",
        "wizard.step5.checklist_3": "3. Em Output, selecione \"{port}\" e defina exatamente o mesmo Port number.",
        "wizard.step5.checklist_4": "4. Recarregue o script (View > Script output > Reload script) e clique em Testar conexão agora.",
        "wizard.step5.test_btn": "Testar conexão agora",
        "wizard.step5.not_tested": "Aguardando teste ao vivo",
        "wizard.step5.testing": "Testando conexão com o FL Studio...",
        "wizard.step5.connected_readonly": "Conectado — modo somente leitura ativo",
        "wizard.step5.test_failed": "Conexão não confirmada",
        "wizard.step5.write_mode_warning": "O modo de escrita foi detectado na inicialização. Reinicie o FL Studio sem escrita habilitada e recarregue a bridge.",
        "wizard.step5.tech_details_show": "Ver detalhe técnico bruto",
        "wizard.step5.tech_details_hide": "Ocultar detalhe técnico bruto",
        "wizard.step5.finish_btn": "Concluir (Abrir Central)",
        "client.state.not_installed": "Não instalado",
        "client.state.missing_config": "Pronto para criar config",
        "client.state.not_registered": "Não registrado",
        "client.state.current": "Configurado",
        "client.state.upgradeable_postfader": "Atualização segura disponível",
        "client.state.conflict": "Conflito (não modificado)",
        "client.state.invalid_json": "JSON inválido / protegido",
        "client.state.cli_available": "CLI disponível",
        "client.state.cli_unavailable": "CLI não encontrado",
        "client.mutation.created": "Criado",
        "client.mutation.added": "Adicionado",
        "client.mutation.updated": "Atualizado",
        "client.mutation.current": "Já configurado",
        "client.mutation.removed": "Desconectado",
        "client.mutation.refused": "Recusado",
        "client.mutation.manual": "Manual",
        "dashboard.title": "Central de Manutenção do PostFader",
        "dashboard.card.bridge": "Bridge do FL Studio",
        "dashboard.card.bridge_current": "Atualizada",
        "dashboard.card.bridge_stale": "Atualização disponível",
        "dashboard.card.bridge_missing": "Não instalada",
        "dashboard.card.bridge_blocked": "Pasta Hardware ausente",
        "dashboard.card.midi": "Porta MIDI",
        "dashboard.card.midi_ok": "Disponível",
        "dashboard.card.midi_none": "Nenhuma porta encontrada",
        "dashboard.card.midi_detail": "{count} porta(s) bidirecional(is): {ports}",
        "dashboard.card.clients": "Clientes de IA",
        "dashboard.card.clients_ok": "{configured} conectado(s)",
        "dashboard.card.clients_none": "Nenhum conectado",
        "dashboard.card.clients_detail": "{configured} configurado(s) de {total} detectado(s): {names}",
        "dashboard.card.clients_empty_detail": "Nenhum cliente MCP detectado automaticamente.",
        "dashboard.card.doctor": "Último Teste (Doctor)",
        "dashboard.card.doctor_not_run": "Não executado",
        "dashboard.card.doctor_not_run_detail": "Clique em Testar Conexão (Doctor) para verificar o FL Studio ao vivo.",
        "dashboard.card.doctor_running": "Testando...",
        "dashboard.card.doctor_pass": "Conectado (somente leitura)",
        "dashboard.card.doctor_partial": "Parcial (modo restrito)",
        "dashboard.card.doctor_fail": "Atenção necessária",
        "dashboard.btn.run_doctor": "Testar Conexão (Doctor)",
        "dashboard.btn.rerun_wizard": "Reconfigurar (Assistente)",
        "dashboard.btn.update_bridge": "Atualizar Bridge",
        "dashboard.btn.manage_clients": "Gerenciar Clientes de IA",
        "dashboard.btn.export_diagnostics": "Exportar Diagnóstico",
        "dashboard.btn.check_updates": "Verificar Atualizações",
        "dashboard.btn.open_release": "Abrir página de download",
        "dashboard.status.fl_running": "FL Studio está em execução — feche-o antes de atualizar a bridge.",
        "dashboard.status.updating_bridge": "Atualizando Universal Bridge...",
        "dashboard.status.bridge_updated": "Universal Bridge atualizada em {target}.",
        "dashboard.status.bridge_unchanged": "Universal Bridge já estava na versão atual.",
        "dashboard.status.bridge_error": "Erro ao atualizar a bridge: {error}",
        "dashboard.status.doctor_error": "Erro ao executar Doctor: {error}",
        "dashboard.status.checking_updates": "Verificando atualizações no GitHub Releases...",
        "dashboard.export.dialog_title": "Salvar Diagnóstico Sanitizado",
        "dashboard.export.file_filter": "Arquivos JSON (*.json)",
        "dashboard.export.saved": "Diagnóstico sanitizado salvo em {path}.",
        "dashboard.export.error": "Falha ao exportar diagnóstico: {error}",
        "dashboard.update.up_to_date": "Você já está usando a versão mais recente ({version}).",
        "dashboard.update.available": "Nova versão disponível: {latest} (atual: {current}).",
        "dashboard.update.error": "Não foi possível verificar atualizações: {error}",
        "dashboard.clients_dialog.title": "Gerenciar Clientes de IA",
        "dashboard.clients_dialog.desc": "Conecte, atualize ou desconecte clientes JSON com backup automático, ou copie os comandos CLI para Codex e Claude Code.",
        "dashboard.clients_dialog.midi_label": "Porta MIDI para registro:",
        "dashboard.clients_dialog.no_midi": "Nenhuma porta MIDI selecionada; comandos usam transporte automático.",
        "dashboard.clients_dialog.cli_section": "Comandos CLI para Codex e Claude Code",
        "dashboard.clients_dialog.codex_add_label": "Codex — Conectar (PowerShell):",
        "dashboard.clients_dialog.codex_remove_label": "Codex — Desconectar:",
        "dashboard.clients_dialog.claude_add_label": "Claude Code — Conectar:",
        "dashboard.clients_dialog.claude_remove_label": "Claude Code — Desconectar:",
        "dashboard.clients_dialog.action_ok": "{client}: {status}",
        "dashboard.clients_dialog.action_error": "Erro na operação: {error}",
        "dashboard.clients_dialog.connect": "Conectar",
        "dashboard.clients_dialog.update": "Atualizar",
        "dashboard.clients_dialog.disconnect": "Desconectar",
    },
    "en": {
        "app.title": "PostFader",
        "app.subtitle": "FL Studio Setup & Maintenance Center",
        "app.readonly_badge": "Read-only by default",
        "app.version_pill": "v{version}",
        "common.back": "Back",
        "common.next": "Next",
        "common.cancel": "Cancel",
        "common.close": "Close",
        "common.refresh": "Refresh",
        "common.copy": "Copy",
        "common.copied": "Copied to clipboard",
        "common.language": "Language",
        "common.lang_pt_br": "Português (Brasil)",
        "common.lang_en": "English",
        "wizard.title": "PostFader Setup Wizard",
        "wizard.step_indicator": "Step {current} of {total}",
        "wizard.step1.title": "1. FL Studio User Data Folder",
        "wizard.step1.desc": "Select your FL Studio user data folder (containing Settings\\Hardware).",
        "wizard.step1.browse": "Browse...",
        "wizard.step1.browse_title": "Select FL Studio User Data Folder",
        "wizard.step1.path_placeholder": "Path to Documents\\Image-Line\\FL Studio",
        "wizard.step1.fl_running_warning": "FL Studio is running (PID(s): {pids}). Close FL Studio before installing or updating the bridge.",
        "wizard.step1.fl_closed_ok": "No running FL Studio process detected.",
        "wizard.step1.recheck": "Re-check",
        "wizard.step1.hardware_ok": "Settings\\Hardware folder found.",
        "wizard.step1.hardware_missing": "Settings\\Hardware folder not found. Launch FL Studio once, close it, and click Re-check.",
        "wizard.step1.path_invalid": "Enter an absolute path to the FL Studio user data folder.",
        "wizard.step2.title": "2. Virtual MIDI Port",
        "wizard.step2.desc": "Choose an existing bidirectional MIDI port on Windows (for example, created in loopMIDI).",
        "wizard.step2.port_label": "Bidirectional MIDI port:",
        "wizard.step2.rescan": "Rescan ports",
        "wizard.step2.scanning": "Scanning MIDI ports...",
        "wizard.step2.probe_error": "Failed to enumerate MIDI ports: {error}",
        "wizard.step2.empty_title": "No bidirectional MIDI port found",
        "wizard.step2.empty_desc": "PostFader does not install MIDI drivers. Install loopMIDI, create a virtual port, and click Rescan ports.",
        "wizard.step2.open_loopmidi": "Open loopMIDI website",
        "wizard.step3.title": "3. Install Universal Bridge",
        "wizard.step3.desc": "Deploy device_UniversalBridge.py into FL Studio's Hardware folder.",
        "wizard.step3.target_label": "Target file:",
        "wizard.step3.install_btn": "Install / Update Bridge",
        "wizard.step3.pill_install": "Install",
        "wizard.step3.pill_update": "Update with backup",
        "wizard.step3.pill_current": "Up to date",
        "wizard.step3.pill_blocked": "Blocked",
        "wizard.step3.status_install": "Ready to install at {target}",
        "wizard.step3.status_update": "Update available (automatic backup) at {target}",
        "wizard.step3.status_current": "Universal Bridge is already up to date at {target}",
        "wizard.step3.status_blocked": "Hardware folder missing at {target}",
        "wizard.step3.deploying": "Deploying Universal Bridge...",
        "wizard.step3.deploy_success": "Universal Bridge installed successfully at {target}.",
        "wizard.step3.deploy_unchanged": "Universal Bridge was already up to date at {target}.",
        "wizard.step3.deploy_backup": "Backup saved to: {path}",
        "wizard.step3.deploy_error": "Could not deploy bridge: {error}",
        "wizard.step4.title": "4. Connect AI Clients",
        "wizard.step4.desc": "Select detected MCP clients to register the read-only server with automatic backups.",
        "wizard.step4.no_midi_port": "Select a MIDI port in Step 2 to generate client configurations.",
        "wizard.step4.preview_toggle": "View exact planned changes",
        "wizard.step4.preview_hide": "Hide planned changes",
        "wizard.step4.apply_btn": "Apply selected",
        "wizard.step4.applying": "Applying registration to selected clients...",
        "wizard.step4.apply_done": "Registration complete: {summary}",
        "wizard.step4.apply_error": "Failed to register clients: {error}",
        "wizard.step4.none_selected": "Select at least one client to apply.",
        "wizard.step4.other_client_btn": "Other client (Copy config)",
        "wizard.step4.config_copied": "JSON configuration (claude-json) copied to clipboard.",
        "wizard.step4.copy_snippet": "Copy snippet",
        "wizard.step5.title": "5. Configure FL Studio & Test",
        "wizard.step5.desc": "In FL Studio, open Options > MIDI settings, enable the selected port on Input (Controller type 'Universal Bridge') and Output with the same Port number, then reload the script.",
        "wizard.step5.checklist_1": "1. In FL Studio, open Options > MIDI settings.",
        "wizard.step5.checklist_2": "2. Under Input, select port \"{port}\", enable it, and set Controller type to 'Universal Bridge' with a Port number (e.g. 10).",
        "wizard.step5.checklist_3": "3. Under Output, select \"{port}\" and assign the exact same Port number.",
        "wizard.step5.checklist_4": "4. Reload the script (View > Script output > Reload script) and click Test connection now.",
        "wizard.step5.test_btn": "Test connection now",
        "wizard.step5.not_tested": "Waiting for live test",
        "wizard.step5.testing": "Testing connection to FL Studio...",
        "wizard.step5.connected_readonly": "Connected — read-only mode active",
        "wizard.step5.test_failed": "Connection not confirmed",
        "wizard.step5.write_mode_warning": "Write mode was detected at startup. Restart FL Studio without write mode enabled and reload the bridge.",
        "wizard.step5.tech_details_show": "Show raw technical details",
        "wizard.step5.tech_details_hide": "Hide raw technical details",
        "wizard.step5.finish_btn": "Finish (Open Maintenance Center)",
        "client.state.not_installed": "Not installed",
        "client.state.missing_config": "Ready to create config",
        "client.state.not_registered": "Not registered",
        "client.state.current": "Configured",
        "client.state.upgradeable_postfader": "Safe upgrade available",
        "client.state.conflict": "Conflict (left untouched)",
        "client.state.invalid_json": "Invalid JSON / protected",
        "client.state.cli_available": "CLI available",
        "client.state.cli_unavailable": "CLI not found",
        "client.mutation.created": "Created",
        "client.mutation.added": "Added",
        "client.mutation.updated": "Updated",
        "client.mutation.current": "Already configured",
        "client.mutation.removed": "Disconnected",
        "client.mutation.refused": "Refused",
        "client.mutation.manual": "Manual",
        "dashboard.title": "PostFader Maintenance Center",
        "dashboard.card.bridge": "FL Studio Bridge",
        "dashboard.card.bridge_current": "Up to date",
        "dashboard.card.bridge_stale": "Update available",
        "dashboard.card.bridge_missing": "Not installed",
        "dashboard.card.bridge_blocked": "Hardware folder missing",
        "dashboard.card.midi": "MIDI Port",
        "dashboard.card.midi_ok": "Available",
        "dashboard.card.midi_none": "No port found",
        "dashboard.card.midi_detail": "{count} bidirectional port(s): {ports}",
        "dashboard.card.clients": "AI Clients",
        "dashboard.card.clients_ok": "{configured} connected",
        "dashboard.card.clients_none": "None connected",
        "dashboard.card.clients_detail": "{configured} configured of {total} detected: {names}",
        "dashboard.card.clients_empty_detail": "No MCP client detected automatically.",
        "dashboard.card.doctor": "Last Doctor Check",
        "dashboard.card.doctor_not_run": "Not run",
        "dashboard.card.doctor_not_run_detail": "Click Test Connection (Doctor) to verify live FL Studio communication.",
        "dashboard.card.doctor_running": "Testing...",
        "dashboard.card.doctor_pass": "Connected (read-only)",
        "dashboard.card.doctor_partial": "Partial (restricted mode)",
        "dashboard.card.doctor_fail": "Attention required",
        "dashboard.btn.run_doctor": "Test Connection (Doctor)",
        "dashboard.btn.rerun_wizard": "Reconfigure (Wizard)",
        "dashboard.btn.update_bridge": "Update Bridge",
        "dashboard.btn.manage_clients": "Manage AI Clients",
        "dashboard.btn.export_diagnostics": "Export Diagnostics",
        "dashboard.btn.check_updates": "Check for Updates",
        "dashboard.btn.open_release": "Open download page",
        "dashboard.status.fl_running": "FL Studio is running — close it before updating the bridge.",
        "dashboard.status.updating_bridge": "Updating Universal Bridge...",
        "dashboard.status.bridge_updated": "Universal Bridge updated at {target}.",
        "dashboard.status.bridge_unchanged": "Universal Bridge was already up to date.",
        "dashboard.status.bridge_error": "Bridge update failed: {error}",
        "dashboard.status.doctor_error": "Doctor check failed: {error}",
        "dashboard.status.checking_updates": "Checking GitHub Releases for updates...",
        "dashboard.export.dialog_title": "Save Sanitized Diagnostics",
        "dashboard.export.file_filter": "JSON Files (*.json)",
        "dashboard.export.saved": "Sanitized diagnostics saved to {path}.",
        "dashboard.export.error": "Failed to export diagnostics: {error}",
        "dashboard.update.up_to_date": "You are already on the latest version ({version}).",
        "dashboard.update.available": "New version available: {latest} (current: {current}).",
        "dashboard.update.error": "Could not check for updates: {error}",
        "dashboard.clients_dialog.title": "Manage AI Clients",
        "dashboard.clients_dialog.desc": "Connect, update, or disconnect JSON clients with automatic backups, or copy CLI commands for Codex and Claude Code.",
        "dashboard.clients_dialog.midi_label": "MIDI port for registration:",
        "dashboard.clients_dialog.no_midi": "No MIDI port selected; commands use automatic transport.",
        "dashboard.clients_dialog.cli_section": "CLI Commands for Codex & Claude Code",
        "dashboard.clients_dialog.codex_add_label": "Codex — Connect (PowerShell):",
        "dashboard.clients_dialog.codex_remove_label": "Codex — Disconnect:",
        "dashboard.clients_dialog.claude_add_label": "Claude Code — Connect:",
        "dashboard.clients_dialog.claude_remove_label": "Claude Code — Disconnect:",
        "dashboard.clients_dialog.action_ok": "{client}: {status}",
        "dashboard.clients_dialog.action_error": "Operation failed: {error}",
        "dashboard.clients_dialog.connect": "Connect",
        "dashboard.clients_dialog.update": "Update",
        "dashboard.clients_dialog.disconnect": "Disconnect",
    },
}

DIAGNOSTIC_MESSAGES: dict[Language, dict[str, str]] = {
    "pt-BR": {
        "missing_fl_installation": "O executável do FL Studio não foi encontrado nas pastas padrão.",
        "bridge_source_unavailable": "Não foi possível ler o arquivo de origem da Universal Bridge no pacote instalado.",
        "missing_hardware_folder": "A pasta Settings\\Hardware do FL Studio ainda não existe. Abra o FL Studio uma vez e feche-o.",
        "missing_bridge": "O script Universal Bridge ainda não está instalado na pasta Hardware do FL Studio.",
        "deployed_bridge_unreadable": "O arquivo da Universal Bridge instalado não pôde ser lido. Verifique as permissões da pasta.",
        "stale_bridge": "A Universal Bridge instalada está desatualizada em relação a esta versão do PostFader. Clique em Atualizar Bridge.",
        "stale_running_bridge": "A bridge em execução no FL Studio está desatualizada. Atualize a bridge e recarregue o script no FL Studio.",
        "missing_midi_configuration": "Nenhuma porta MIDI virtual foi configurada para o PostFader.",
        "native_midi_probe_failed": "Não foi possível listar as portas MIDI do sistema operacional.",
        "zero_midi_endpoints": "Nenhuma porta MIDI está disponível no sistema. Verifique o loopMIDI.",
        "ambiguous_endpoint": "Mais de uma porta MIDI corresponde ao nome configurado. Use um nome exato e único.",
        "missing_configured_endpoint": "A porta MIDI de entrada configurada não foi encontrada no sistema.",
        "missing_matching_output": "A porta MIDI de saída correspondente não foi encontrada no sistema.",
        "live_bridge_unavailable": "O FL Studio não respondeu ao teste ao vivo. Confirme se o FL Studio está aberto e se a Universal Bridge está ativa em Options > MIDI settings.",
        "incompatible_fl_or_protocol": "A versão do FL Studio ou do protocolo da bridge não é compatível com esta verificação.",
        "invalid_host_configuration": "A configuração de caminho ou porta do host é inválida.",
        "writes_enabled_at_startup": "O modo de escrita foi detectado na inicialização. Reinicie o FL Studio e remova FL_BRIDGE_ENABLE_WRITES da configuração.",
    },
    "en": {
        "missing_fl_installation": "FL Studio executable was not found in the standard folders.",
        "bridge_source_unavailable": "The packaged Universal Bridge source could not be read.",
        "missing_hardware_folder": "FL Studio's Settings\\Hardware folder does not exist yet. Launch FL Studio once and close it.",
        "missing_bridge": "The Universal Bridge script is not installed in FL Studio's Hardware folder yet.",
        "deployed_bridge_unreadable": "The deployed Universal Bridge file could not be read. Check folder permissions.",
        "stale_bridge": "The deployed Universal Bridge is out of date for this PostFader version. Click Update Bridge.",
        "stale_running_bridge": "The running bridge inside FL Studio is out of date. Update the bridge and reload the script in FL Studio.",
        "missing_midi_configuration": "No virtual MIDI port is configured for PostFader.",
        "native_midi_probe_failed": "Could not enumerate operating-system MIDI endpoints.",
        "zero_midi_endpoints": "No MIDI endpoints are available on this system. Check loopMIDI.",
        "ambiguous_endpoint": "More than one MIDI endpoint matched the configured name. Use a unique exact name.",
        "missing_configured_endpoint": "The configured MIDI input endpoint was not found.",
        "missing_matching_output": "The matching MIDI output endpoint was not found.",
        "live_bridge_unavailable": "FL Studio did not respond to the live handshake. Verify FL Studio is open and Universal Bridge is enabled in Options > MIDI settings.",
        "incompatible_fl_or_protocol": "The FL Studio or bridge protocol version failed the compatibility check.",
        "invalid_host_configuration": "The configured host path or MIDI port is invalid.",
        "writes_enabled_at_startup": "Write mode was detected at startup. Restart FL Studio and remove FL_BRIDGE_ENABLE_WRITES from client configuration.",
    },
}


def _system_locale_name() -> str | None:
    if os.name == "nt":
        windll = getattr(ctypes, "windll", None)
        if windll is not None:
            try:
                lang_id = windll.kernel32.GetUserDefaultUILanguage()
                # Windows primary language ID 0x16 is LANG_PORTUGUESE.
                if (int(lang_id) & 0x3FF) == 0x16:
                    return "pt_BR"
            except (AttributeError, OSError, ValueError):
                pass
    try:
        current = locale.getlocale()[0]
    except (ValueError, locale.Error):
        current = None
    if current:
        return current
    for env_var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(env_var, "").strip()
        if value:
            return value
    return None


def detect_default_language(locale_name: str | None = None) -> Language:
    """Return ``'pt-BR'`` for Portuguese locales and ``'en'`` otherwise."""

    candidate = _system_locale_name() if locale_name is None else locale_name
    normalized = (candidate or "").strip().lower()
    if normalized.startswith(("pt", "portuguese")):
        return "pt-BR"
    return "en"


def default_settings_path() -> Path:
    """Return the per-user location for ``gui-settings.json``."""

    if os.name == "nt":
        appdata = os.environ.get("APPDATA", "").strip()
        base = Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")
        return base / "PostFader" / "gui-settings.json"
    xdg_config = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg_config) if xdg_config else (Path.home() / ".config")
    return base / "postfader" / "gui-settings.json"


def _read_gui_settings(settings_path: Path) -> dict[str, object] | None:
    try:
        if settings_path.is_symlink() or settings_path.parent.is_symlink():
            return None
        if not settings_path.is_file():
            return None
        raw = settings_path.read_text(encoding="utf-8")
        parsed = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return dict(parsed) if isinstance(parsed, dict) else None


def _update_gui_settings(
    settings_path: Path, updates: Mapping[str, object]
) -> None:
    """Atomically merge ``updates`` into ``gui-settings.json``."""

    if settings_path.is_symlink() or settings_path.parent.is_symlink():
        raise OSError("refusing to write settings to a symlinked path")

    payload: dict[str, object] = {}
    if os.path.lexists(settings_path) and settings_path.is_file():
        existing = _read_gui_settings(settings_path)
        if existing is not None:
            payload = existing

    payload.update(updates)
    rendered = json.dumps(payload, indent=2, sort_keys=True) + "\n"

    settings_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=settings_path.parent,
            prefix=f".{settings_path.name}.tmp-",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, settings_path)
    except Exception:
        if tmp_path is not None and os.path.lexists(tmp_path):
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def load_language_preference(
    settings_path: Path,
    *,
    fallback_locale: str | None = None,
) -> Language:
    """Load persisted GUI language or fall back to detected default language."""

    parsed = _read_gui_settings(settings_path)
    if parsed is not None:
        selected = parsed.get("language")
        if selected == "pt-BR":
            return "pt-BR"
        if selected == "en":
            return "en"
    return detect_default_language(fallback_locale)


def save_language_preference(settings_path: Path, language: Language) -> None:
    """Atomically persist the selected GUI language in ``gui-settings.json``."""

    if language not in SUPPORTED_LANGUAGES:
        raise ValueError(f"unsupported language: {language!r}")
    _update_gui_settings(settings_path, {"language": language})


def load_saved_user_data_dir(settings_path: Path) -> Path | None:
    """Load a persisted custom FL Studio user-data folder if valid and absolute."""

    parsed = _read_gui_settings(settings_path)
    if parsed is None:
        return None
    raw = parsed.get("user_data_dir")
    if not isinstance(raw, str) or not raw.strip():
        return None
    candidate = Path(raw.strip())
    if not candidate.is_absolute():
        return None
    return candidate


def save_user_data_dir(settings_path: Path, user_data_dir: Path) -> None:
    """Atomically persist a selected absolute FL Studio user-data folder."""

    raw = os.fspath(user_data_dir).strip()
    if not raw or not Path(raw).is_absolute():
        raise ValueError(f"user_data_dir must be an absolute path: {raw!r}")
    _update_gui_settings(settings_path, {"user_data_dir": raw})


def tr(key: str, language: Language, **params: object) -> str:
    """Translate a UI catalog key for ``language`` with optional formatting."""

    catalog = TRANSLATIONS.get(language, TRANSLATIONS["en"])
    template = catalog.get(key) or TRANSLATIONS["en"].get(key, key)
    if params:
        return template.format(**params)
    return template


def translate_diagnostic_code(
    code: str,
    fallback_message: str,
    language: Language,
) -> str:
    """Translate a known ``diagnostics.py`` failure code or return fallback text."""

    catalog = DIAGNOSTIC_MESSAGES.get(language, DIAGNOSTIC_MESSAGES["en"])
    return catalog.get(code, fallback_message)
