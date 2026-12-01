import asyncio
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram_geo_report_bot.entries import EntryError
from telegram_geo_report_bot.handlers.admin import handle_admin_callback, show_dashboard
from telegram_geo_report_bot.operation_lock import OperationLockedError
from telegram_geo_report_bot.umap.client import UMapAuthenticationError
from telegram_geo_report_bot.umap.merge import MergeSummary
from telegram_geo_report_bot.umap.session_store import UMapSessionError
from telegram_geo_report_bot.umap.sync import SyncResult, UMapSyncError

from umap_helpers import make_umap_services


class AdminMapUpdateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.services = make_umap_services(Path(self.temporary.name), allow_write=True)
        self.services.admins.add(7)
        self.context = SimpleNamespace(
            user_data={},
            application=SimpleNamespace(bot_data={"services": self.services}),
        )
        self.update = SimpleNamespace(
            effective_user=SimpleNamespace(id=7),
            effective_chat=SimpleNamespace(id=7),
            callback_query=SimpleNamespace(data="admin:umap", answer=AsyncMock()),
        )

    def set_services(self, services):
        self.context.application.bot_data["services"] = services

    def result(self, *, applied=True, verified=True):
        return SyncResult(
            MergeSummary(added=2, updated=1, removed=0, unchanged=3),
            applied=applied, verified=verified,
        )

    async def test_dashboard_shows_update_button_only_when_map_is_configured(self):
        for configured in (True, False):
            with self.subTest(configured=configured):
                services = self.services
                if not configured:
                    config = replace(services.settings.config, umap=None)
                    services = replace(services, settings=replace(services.settings, config=config))
                self.set_services(services)
                with patch("telegram_geo_report_bot.handlers.admin._show_card", new=AsyncMock()) as card:
                    await show_dashboard(self.update, self.context)
                buttons = [button for row in card.await_args.args[3] for button in row]
                updates = [b for b in buttons if b.callback_data == "admin:umap"]
                self.assertEqual(int(configured), len(updates))
                if configured:
                    self.assertEqual("🗺️ Karte aktualisieren", updates[0].text)

    async def test_click_uses_existing_sync_with_apply_and_shows_verified_summary(self):
        with (
            patch("telegram_geo_report_bot.handlers.admin._show_card", new=AsyncMock()) as card,
            patch("telegram_geo_report_bot.handlers.admin.synchronize", return_value=self.result()) as sync,
        ):
            await handle_admin_callback(self.update, self.context)
        sync.assert_called_once_with(self.services, apply=True)
        self.update.callback_query.answer.assert_awaited_once_with()
        self.assertIn("wird aktualisiert", card.await_args_list[0].args[2])
        self.assertIn("aktualisiert und geprüft", card.await_args.args[2])
        self.assertIn("Neu: 2", card.await_args.args[2])
        self.assertIn("Geändert: 1", card.await_args.args[2])
        self.assertIn("Unverändert: 3", card.await_args.args[2])
        self.assertEqual("admin:dashboard", card.await_args.args[3][0][0].callback_data)
        self.assertFalse(self.context.application.bot_data["umap_ui_lock"].locked())

    async def test_unchanged_map_is_reported_as_already_current(self):
        with (
            patch("telegram_geo_report_bot.handlers.admin._show_card", new=AsyncMock()) as card,
            patch("telegram_geo_report_bot.handlers.admin.synchronize", return_value=self.result(applied=False)),
        ):
            await handle_admin_callback(self.update, self.context)
        self.assertIn("bereits aktuell", card.await_args.args[2])

    async def test_disabled_write_gate_or_map_never_calls_sync(self):
        for missing_config in (False, True):
            with self.subTest(missing_config=missing_config):
                settings = replace(self.services.settings, umap_write_enabled=False)
                if missing_config:
                    settings = replace(settings, config=replace(settings.config, umap=None))
                self.set_services(replace(self.services, settings=settings))
                with (
                    patch("telegram_geo_report_bot.handlers.admin._show_card", new=AsyncMock()) as card,
                    patch("telegram_geo_report_bot.handlers.admin.synchronize") as sync,
                ):
                    await handle_admin_callback(self.update, self.context)
                sync.assert_not_called()
                self.assertNotIn("✅", card.await_args.args[2])

    async def test_non_admin_cannot_trigger_sync_even_with_forged_callback(self):
        self.update.effective_user.id = 999
        with (
            patch("telegram_geo_report_bot.handlers.admin.replace_admin_card", new=AsyncMock()) as card,
            patch("telegram_geo_report_bot.handlers.admin.synchronize") as sync,
        ):
            await handle_admin_callback(self.update, self.context)
        sync.assert_not_called()
        self.assertIn("Kein Admin-Zugriff", card.await_args.args[2])

    async def test_known_failures_show_no_success_and_release_ui_lock(self):
        failures = [UMapSyncError("verification failed"), UMapAuthenticationError("login failed"),
                    UMapSessionError("session missing"), OperationLockedError("already running"),
                    EntryError("storage unreadable"), ValueError("photo unreadable"), OSError("read failed")]
        for failure in failures:
            with self.subTest(failure=type(failure).__name__):
                with (
                    patch("telegram_geo_report_bot.handlers.admin._show_card", new=AsyncMock()) as card,
                    patch("telegram_geo_report_bot.handlers.admin.synchronize", side_effect=failure),
                ):
                    await handle_admin_callback(self.update, self.context)
                self.assertIn("konnte nicht aktualisiert", card.await_args.args[2])
                self.assertNotIn("✅", card.await_args.args[2])
                self.assertFalse(self.context.application.bot_data["umap_ui_lock"].locked())

    async def test_unverified_result_is_not_reported_as_success(self):
        with (
            patch("telegram_geo_report_bot.handlers.admin._show_card", new=AsyncMock()) as card,
            patch("telegram_geo_report_bot.handlers.admin.synchronize", return_value=self.result(verified=False)),
        ):
            await handle_admin_callback(self.update, self.context)
        self.assertIn("nicht bestätigt", card.await_args.args[2])
        self.assertNotIn("✅", card.await_args.args[2])

    async def test_double_click_while_progress_message_is_sent_starts_only_one_sync(self):
        entered = asyncio.Event()
        proceed = asyncio.Event()

        async def show_card(update, context, text, keyboard):
            if "wird aktualisiert" in text:
                entered.set()
                await proceed.wait()

        with (
            patch("telegram_geo_report_bot.handlers.admin._show_card", new=AsyncMock(side_effect=show_card)) as card,
            patch("telegram_geo_report_bot.handlers.admin.synchronize", return_value=self.result()) as sync,
        ):
            first = asyncio.create_task(handle_admin_callback(self.update, self.context))
            try:
                await asyncio.wait_for(entered.wait(), timeout=2)
                await handle_admin_callback(self.update, self.context)
                sync.assert_not_called()
                self.assertIn("läuft bereits", card.await_args.args[2])
            finally:
                proceed.set()
                await first
            sync.assert_called_once_with(self.services, apply=True)
        self.assertFalse(self.context.application.bot_data["umap_ui_lock"].locked())
