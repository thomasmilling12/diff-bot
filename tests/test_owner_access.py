"""Server-owner authorization remains role-free without weakening pause guards."""
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

import discord
from discord.ext import commands

from utils.activity_pause import ActivityPause
from utils.owner_access import has_any_role_or_server_owner, is_server_owner


def make_member(user_id, owner_id, roles=()):
    guild = SimpleNamespace(owner_id=owner_id)
    return SimpleNamespace(id=user_id, guild=guild, roles=list(roles))


class OwnerAccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_passes_role_gate_without_any_roles(self):
        @has_any_role_or_server_owner("Host", 42)
        async def host_command(ctx):
            return True

        owner = make_member(100, 100)
        ctx = SimpleNamespace(guild=owner.guild, author=owner)
        predicate = host_command.__commands_checks__[0]

        self.assertTrue(is_server_owner(owner))
        self.assertTrue(await predicate(ctx))

    async def test_staff_role_still_passes_and_regular_member_is_denied(self):
        @has_any_role_or_server_owner("Host", 42)
        async def host_command(ctx):
            return True

        predicate = host_command.__commands_checks__[0]
        guild = SimpleNamespace(owner_id=100)
        staff = SimpleNamespace(
            id=200,
            guild=guild,
            roles=[SimpleNamespace(id=42, name="Host")],
        )
        member = make_member(300, 100)

        self.assertTrue(await predicate(SimpleNamespace(guild=guild, author=staff)))
        with self.assertRaises(commands.MissingAnyRole):
            await predicate(SimpleNamespace(guild=guild, author=member))

    async def test_activity_pause_still_blocks_server_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = ActivityPause(Path(tmp) / "pause.json", lambda path, value: None)

            class OwnerOnlyView(discord.ui.View):
                async def interaction_check(self, interaction):
                    return is_server_owner(interaction.user)

            state.protect_view(OwnerOnlyView, "meets")
            view = OwnerOnlyView()
            owner = make_member(100, 100)
            interaction = SimpleNamespace(
                user=owner,
                response=SimpleNamespace(
                    is_done=lambda: False,
                    send_message=AsyncMock(),
                ),
                followup=SimpleNamespace(send=AsyncMock()),
            )

            self.assertFalse(await view.interaction_check(interaction))
            interaction.response.send_message.assert_awaited_once()
            self.assertIn(
                "temporarily paused",
                interaction.response.send_message.await_args.args[0],
            )
