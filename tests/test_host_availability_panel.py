"""Offline host-panel rendering, routing, authorization, and data-preservation checks."""
import ast
import asyncio
import copy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import discord
from utils import reminder_layouts
from utils.owner_access import is_server_owner

NAMES = {
    "_hrsvp_uid", "_hrsvp_reset", "_hrsvp_build_header_embed", "_hrsvp_build_meet_embed",
    "_hrsvp_week_key", "_hrsvp_availability_slot", "_hrsvp_is_staff",
    "_hrsvp_response_state", "_hrsvp_response_error",
    "_hrsvp_responded_uids",
    "_HrsvpHeaderView", "_HrsvpMeetView", "_HrsvpResponsesBtn", "_HrsvpResponsesPages",
    "_HrsvpStaffToolsBtn", "_HrsvpStaffActions", "_HrsvpResetConfirmModal",
    "_HrsvpResetBtn", "_HrsvpMyStatusBtn", "HostRSVPView", "_HostAvailModal",
    "_HostMaybeModal", "_HostRSVPBtn", "_hrsvp_days_sorted", "_hrsvp_update_panel",
    "_hrsvp_update_panel_inner",
    "_host_nudge_targets",
}
tree = ast.parse(Path("bot.py").read_text())
module = ast.Module(body=[n for n in tree.body if getattr(n, "name", None) in NAMES],
                    type_ignores=[])


class HostAvailabilityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.days = ["Meet 1", "Meet 2", "Meet 3"]
        self.data = {day: {"yes": [], "maybe": [], "no": []} for day in self.days}
        self.schedule = {"days": {
            "Meet 1": {"ts": 900, "class": "Past"},
            "Meet 2": {"ts": 2000, "class": "Sports", "host_id": 1, "host_status": "yes"},
            "Meet 3": {"class": "TBD"},
        }}
        self.ns = {
            "discord": discord, "asyncio": asyncio, "datetime": datetime,
            "timedelta": timedelta, "_EST_TZ": ZoneInfo("America/New_York"),
            "utc_now": lambda: datetime.now(timezone.utc), "time": SimpleNamespace(time=lambda: 1000),
            "_HRSVP_DAYS": self.days, "_LEADERSHIP_ROLE_IDS": {20}, "HOST_ROLE_ID": 10,
            "_reminder_ui": reminder_layouts, "_hrsvp_panel_lock": asyncio.Lock(),
            "_hrsvp_load": lambda: copy.deepcopy(self.data), "_hrsvp_save": Mock(side_effect=self.save),
            "_asched_load": lambda: copy.deepcopy(self.schedule),
            "_asched_slot_ts": lambda entry: int(entry["ts"]) if entry.get("ts") is not None else None,
            "_hrsvp_entry_ts": lambda entry: entry.get("ts"),
            "_this_week_weekday_ts": lambda *args: 2200, "_parse_meet_ts": lambda *args: 2200,
            "_hrel_track_rsvp": Mock(),
            "_is_server_owner": is_server_owner,
            "_readable_host": lambda guild, uid: f"Host {uid}",
        }
        exec(compile(module, "bot.py", "exec"), self.ns)
        self.real_update = self.ns["_hrsvp_update_panel"]
        self.ns["_hrsvp_update_panel"] = AsyncMock()

    def save(self, data):
        self.data = copy.deepcopy(data)

    def interaction(self, roles=(10,), administrator=False):
        return SimpleNamespace(
            user=SimpleNamespace(id=1, roles=[SimpleNamespace(id=r) for r in roles],
                                 guild_permissions=SimpleNamespace(administrator=administrator)),
            client=object(), guild=SimpleNamespace(
                get_member=lambda uid: SimpleNamespace(display_name=f"Host {uid}"),
                get_role=lambda rid: SimpleNamespace(members=[
                    SimpleNamespace(id=uid, bot=False) for uid in (1, 2, 3)])),
            response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock(),
                                     send_modal=AsyncMock(), edit_message=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )

    async def test_compact_header_counts_assignment_not_volunteers(self):
        self.data["Meet 1"]["yes"] = [{"uid": "1"}]
        self.data["Meet 3"]["yes"] = [{"uid": "2"}]
        embed = self.ns["_hrsvp_build_header_embed"]()
        self.assertIn("1/3 hosts assigned", embed.description)
        self.assertIn("2 hosts responded", embed.description)
        self.assertLess(len(embed), 700)

    async def test_card_separates_scheduled_time_from_visible_proposals(self):
        self.data["Meet 2"]["yes"] = [{"uid": "2", "ts": 3000, "theme": "Proposed theme"}]
        embed = self.ns["_hrsvp_build_meet_embed"]("Meet 2")
        self.assertIn("<t:2000:F>", embed.description)
        self.assertNotIn("3000", embed.description)
        self.assertIn("Scheduled:", embed.description)
        self.assertIn("<t:3000:f>", embed.fields[0].value)
        self.assertIn("proposed hosting", embed.fields[0].name)
        self.assertIn("Proposed theme", embed.fields[0].value)
        self.assertIn("Host 2", embed.fields[0].value)
        self.assertIn("Assigned host:** <@1>", embed.description)
        self.assertIn("1 available", embed.description)
        self.assertNotIn("0 maybe", embed.description)
        self.schedule["days"]["Meet 2"]["host_status"] = "maybe"
        embed = self.ns["_hrsvp_build_meet_embed"]("Meet 2")
        self.assertIn("Needs assignment", embed.description)
        self.assertIn("Tentative", embed.description)

    async def test_order_preserves_slot_ids_upcoming_then_unscheduled_then_past(self):
        self.assertEqual(self.ns["_hrsvp_days_sorted"](), ["Meet 2", "Meet 3", "Meet 1"])

    def set_clock(self, year, month, day, hour=0, minute=0):
        now = datetime(year, month, day, hour, minute, tzinfo=self.ns["_EST_TZ"])
        self.ns["time"] = SimpleNamespace(time=lambda: now.timestamp())
        return now

    async def test_monday_rollover_opens_cards_without_changing_stored_data(self):
        self.set_clock(2026, 10, 26, 0, 1)
        for day, date in zip(self.days, (22, 21, 23)):
            self.schedule["days"][day] = {
                "ts": datetime(2026, 10, date, 20, tzinfo=self.ns["_EST_TZ"]).timestamp(),
                "host_id": 123, "host_status": "yes", "class": "Last week's theme",
                "locked": True,
            }
        self.schedule["console_message_ids"] = {"header": 100}
        self.schedule["panel_message_ids"] = {"header": 200}
        self.data["panel_message_ids"] = {"header": 10, "Meet 1": 11, "Meet 2": 12, "Meet 3": 13}
        self.data["Meet 1"]["yes"] = [{"uid": "1", "theme": "Saved proposal"}]
        before_schedule, before_data = copy.deepcopy(self.schedule), copy.deepcopy(self.data)
        header = self.ns["_hrsvp_build_header_embed"]()
        self.assertIn("0/3 hosts assigned", header.description)
        self.assertIn("1 hosts responded", header.description)
        for day in self.days:
            self.assertEqual(self.ns["_hrsvp_response_state"](day), (False, False, False))
            embed = self.ns["_hrsvp_build_meet_embed"](day)
            self.assertIn("Date and time awaiting scheduling.", embed.description)
            self.assertIn("Needs assignment", embed.description)
            self.assertNotIn("Past", embed.description)
            self.assertNotIn("<@123>", embed.description)
            self.assertNotIn("Last week's theme", embed.title)
            view = self.ns["_HrsvpMeetView"](day)
            self.assertTrue(view.is_persistent())
            self.assertTrue(all(not item.disabled for item in view.children))
            self.assertIsNone(self.ns["_hrsvp_response_error"](self.interaction().user, day))
        self.assertEqual(self.ns["_hrsvp_days_sorted"](), self.days)
        self.assertEqual(self.schedule, before_schedule)
        self.assertEqual(self.data, before_data)
        self.ns["_hrsvp_save"].assert_not_called()

    async def test_rollover_is_at_monday_midnight_in_new_york_not_utc(self):
        ts = datetime(2026, 10, 23, 20, tzinfo=self.ns["_EST_TZ"]).timestamp()
        self.schedule["days"]["Meet 1"] = {"ts": ts}
        self.set_clock(2026, 10, 25, 23, 59)
        self.assertEqual(self.ns["_hrsvp_response_state"]("Meet 1"), (True, False, True))
        self.set_clock(2026, 10, 26)
        self.assertEqual(self.ns["_hrsvp_response_state"]("Meet 1"), (False, False, False))

    async def test_same_week_past_current_future_and_next_week_dates_are_preserved(self):
        self.set_clock(2026, 10, 28, 12)
        for day, date in zip(self.days, (27, 29, 3)):
            month = 11 if date == 3 else 10
            self.schedule["days"][day] = {
                "ts": datetime(2026, month, date, 20, tzinfo=self.ns["_EST_TZ"]).timestamp(),
                "host_id": 123, "host_status": "yes", "class": "Scheduled",
            }
        self.assertTrue(self.ns["_hrsvp_response_state"]("Meet 1")[2])
        for day in ("Meet 2", "Meet 3"):
            self.assertEqual(self.ns["_hrsvp_response_state"](day), (False, False, False))
        for day in self.days:
            embed = self.ns["_hrsvp_build_meet_embed"](day)
            self.assertIn(f"<t:{int(self.schedule['days'][day]['ts'])}:F>", embed.description)
            self.assertIn("<@123>", embed.description)
        self.assertIn("3/3 hosts assigned", self.ns["_hrsvp_build_header_embed"]().description)
        self.assertEqual(self.ns["_hrsvp_days_sorted"](), ["Meet 2", "Meet 3", "Meet 1"])

    async def test_year_boundary_and_dst_week_rollover(self):
        for now, previous in (
            ((2027, 1, 4), (2026, 12, 31)),
            ((2026, 11, 2), (2026, 10, 30)),
            ((2026, 3, 9), (2026, 3, 6)),
        ):
            self.set_clock(*now)
            self.schedule["days"]["Meet 1"] = {
                "ts": datetime(*previous, 20, tzinfo=self.ns["_EST_TZ"]).timestamp(),
            }
            self.assertEqual(self.ns["_hrsvp_response_state"]("Meet 1"), (False, False, False))

    async def test_unknown_date_does_not_discard_assignment(self):
        self.set_clock(2026, 10, 26)
        slot = {"host_id": 123, "host_status": "yes", "class": "Pending date"}
        self.schedule["days"]["Meet 1"] = slot
        self.assertEqual(self.ns["_hrsvp_availability_slot"](slot), slot)
        self.assertFalse(self.ns["_hrsvp_response_state"]("Meet 1")[2])
        self.assertIn("<@123>", self.ns["_hrsvp_build_meet_embed"]("Meet 1").description)

    async def test_new_week_response_saves_without_unlocking_or_reassigning_old_slot(self):
        self.set_clock(2026, 10, 26)
        self.schedule["days"]["Meet 1"] = {
            "ts": datetime(2026, 10, 22, 20, tzinfo=self.ns["_EST_TZ"]).timestamp(),
            "host_id": 123, "host_status": "yes", "locked": True,
        }
        before = copy.deepcopy(self.schedule)
        button = self.ns["_HostRSVPBtn"]("Meet 1", "no", "?", discord.ButtonStyle.secondary)
        await button.callback(self.interaction())
        self.assertEqual(self.data["Meet 1"]["no"], ["1"])
        self.assertEqual(self.schedule, before)
        self.ns["_hrsvp_save"].assert_called_once()

    async def test_view_layout_and_persistent_legacy_routing(self):
        aggregate = self.ns["HostRSVPView"]()
        self.assertTrue(aggregate.is_persistent())
        self.assertEqual(len(aggregate.to_components()), 5)
        ids = {c.custom_id for c in aggregate.children}
        self.assertIn("hrsvp_reset_all", ids)
        self.assertIn("hrsvp_Meet_1_yes", ids)
        header = self.ns["_HrsvpHeaderView"]()
        self.assertNotIn("hrsvp_reset_all", {c.custom_id for c in header.children})
        self.assertTrue({c.custom_id for c in header.children}.issubset(ids))
        for day in self.days:
            view = self.ns["_HrsvpMeetView"](day)
            self.assertTrue(view.is_persistent())
            self.assertTrue({c.custom_id for c in view.children}.issubset(ids))
            self.assertEqual([c.disabled for c in view.children[:3]], [day == "Meet 1"] * 3)
            self.assertFalse(view.children[3].disabled)
            self.assertEqual(len(view.to_components()), 2)

    async def test_old_buttons_cannot_change_closed_meet(self):
        before = copy.deepcopy(self.data)
        for choice in ("yes", "maybe", "no"):
            interaction = self.interaction()
            button = self.ns["_HostRSVPBtn"]("Meet 1", choice, "?", discord.ButtonStyle.secondary)
            await button.callback(interaction)
            interaction.response.send_message.assert_awaited_once()
            interaction.response.send_modal.assert_not_awaited()
        self.assertEqual(self.data, before)
        self.ns["_hrsvp_save"].assert_not_called()

    async def test_forms_recheck_role_week_and_meet_at_submit(self):
        for modal_name in ("_HostAvailModal", "_HostMaybeModal"):
            for scenario in ("past", "role", "week"):
                modal = self.ns[modal_name]("Meet 2")
                interaction = self.interaction(roles=() if scenario == "role" else (10,))
                if scenario == "past":
                    self.schedule["days"]["Meet 2"]["ts"] = 900
                if scenario == "week":
                    modal.week = "old-week"
                await modal.on_submit(interaction)
                interaction.followup.send.assert_awaited_once()
                self.ns["_hrsvp_save"].assert_not_called()
                self.schedule["days"]["Meet 2"]["ts"] = 2000

    async def test_available_maybe_unavailable_still_save_and_replace(self):
        interaction = self.interaction()
        modal = self.ns["_HostAvailModal"]("Meet 2")
        modal.day_time_input._value = "Thursday 8 PM"
        modal.theme_input._value = "Sports"
        await modal.on_submit(interaction)
        self.assertEqual(self.data["Meet 2"]["yes"][0]["uid"], "1")
        modal = self.ns["_HostMaybeModal"]("Meet 2")
        modal.day_pref._value = "Friday"
        await modal.on_submit(self.interaction())
        self.assertFalse(self.data["Meet 2"]["yes"])
        self.assertEqual(self.data["Meet 2"]["maybe"][0]["day"], "Friday")
        button = self.ns["_HostRSVPBtn"]("Meet 2", "no", "?", discord.ButtonStyle.secondary)
        await button.callback(self.interaction())
        self.assertEqual(self.data["Meet 2"]["no"], ["1"])
        self.assertFalse(self.data["Meet 2"]["maybe"])
        await button.callback(self.interaction())
        self.assertEqual(self.data["Meet 2"]["no"], ["1"])
        self.assertIn("1", self.ns["_hrsvp_responded_uids"]())

    async def test_response_confirmation_precedes_panel_refresh(self):
        for response_type in ("available", "maybe", "unavailable"):
            interaction = self.interaction()

            async def refresh_after_ack(_client):
                self.assertGreater(interaction.followup.send.await_count, 0)

            self.ns["_hrsvp_update_panel"].side_effect = refresh_after_ack
            if response_type == "available":
                modal = self.ns["_HostAvailModal"]("Meet 2")
                modal.day_time_input._value = "Thursday 8 PM"
                modal.theme_input._value = "Sports"
                await modal.on_submit(interaction)
            elif response_type == "maybe":
                modal = self.ns["_HostMaybeModal"]("Meet 2")
                modal.day_pref._value = "Friday"
                await modal.on_submit(interaction)
            else:
                button = self.ns["_HostRSVPBtn"]("Meet 2", "no", "?", discord.ButtonStyle.secondary)
                await button.callback(interaction)
            self.assertEqual(interaction.followup.send.await_count, 1)

    async def test_staff_reopen_close_preserves_data_and_schedule(self):
        self.data["Meet 1"]["yes"] = [{"uid": "3", "ts": 900}]
        before = copy.deepcopy(self.schedule)
        action = self.ns["_HrsvpStaffActions"]()
        action._values = ["reopen:Meet 1"]
        await action.callback(self.interaction(roles=(20,)))
        self.assertEqual(self.ns["_hrsvp_response_state"]("Meet 1"), (True, True, False))
        self.assertFalse(self.ns["_HrsvpMeetView"]("Meet 1").children[0].disabled)
        self.assertEqual(self.data["Meet 1"]["yes"], [{"uid": "3", "ts": 900}])
        self.assertEqual(self.schedule, before)
        self.schedule["days"]["Meet 1"]["ts"] = 800
        self.assertTrue(self.ns["_hrsvp_response_state"]("Meet 1")[2])
        self.schedule = before
        self.data["response_reopen"]["Meet 1"]["week"] = "old"
        self.assertTrue(self.ns["_hrsvp_response_state"]("Meet 1")[2])
        action._values = ["close:Meet 1"]
        await action.callback(self.interaction(roles=(20,)))
        self.assertNotIn("Meet 1", self.data["response_reopen"])

    async def test_staff_tools_and_reset_are_permission_checked(self):
        interaction = self.interaction()
        await self.ns["_HrsvpStaffToolsBtn"]().callback(interaction)
        self.assertNotIn("view", interaction.response.send_message.call_args.kwargs)
        for value in ("reset", "reopen:Meet 1", "refresh"):
            action = self.ns["_HrsvpStaffActions"]()
            action._values = [value]
            await action.callback(self.interaction())
        modal = self.ns["_HrsvpResetConfirmModal"]()
        modal.confirm._value = "RESET"
        await modal.on_submit(self.interaction())
        self.ns["_hrsvp_save"].assert_not_called()

    async def test_reset_requires_confirmation_and_preserves_panel_ids(self):
        self.data["panel_message_ids"] = {"header": 10, "Meet 1": 11, "Meet 2": 12, "Meet 3": 13}
        self.data["Meet 1"]["no"] = ["1"]
        schedule_before = copy.deepcopy(self.schedule)
        week_before = self.ns["_hrsvp_week_key"]()
        state_before = self.ns["_hrsvp_response_state"]("Meet 1")
        modal = self.ns["_HrsvpResetConfirmModal"]()
        modal.confirm._value = "no"
        await modal.on_submit(self.interaction(roles=(20,)))
        self.ns["_hrsvp_save"].assert_not_called()
        modal.confirm._value = "RESET"
        interaction = self.interaction(roles=(20,))
        await modal.on_submit(interaction)
        self.assertEqual(self.data["Meet 1"]["no"], [])
        self.assertEqual(self.data["panel_message_ids"]["header"], 10)
        self.assertEqual(self.schedule, schedule_before)
        self.assertEqual(self.ns["_hrsvp_week_key"](), week_before)
        self.assertEqual(self.ns["_hrsvp_response_state"]("Meet 1"), state_before)
        payload = interaction.followup.send.await_args
        self.assertTrue(payload.kwargs["ephemeral"])
        self.assertIn("responses have been cleared.", payload.args[0])
        self.assertIn("Scheduled dates, assigned hosts, and weekly reset timing are unchanged", payload.args[0])
        self.assertIn("Past meets remain closed", payload.args[0])
        self.assertNotIn("for the new week", payload.args[0])

    async def test_private_details_paginate_without_losing_proposals(self):
        self.data["Meet 2"]["yes"] = [
            {"uid": str(i), "ts": 3000+i, "theme": "x"*100} for i in range(80)]
        interaction = self.interaction()
        await self.ns["_HrsvpResponsesBtn"]("Meet 2").callback(interaction)
        payload = interaction.response.send_message.call_args.kwargs
        view = payload["view"]
        self.assertTrue(payload["ephemeral"])
        self.assertGreater(len(view.pages), 1)
        self.assertEqual(sum(page.count("Proposed:") for page in view.pages), 80)
        self.assertTrue(all(len(page) <= 3500 for page in view.pages))
        self.assertTrue(view.previous.disabled)
        await view.next_page.callback(interaction)
        self.assertEqual(view.index, 1)
        self.assertFalse(view.previous.disabled)

    async def test_existing_panel_updates_in_place_and_remaps_only_message_positions(self):
        self.data["panel_message_ids"] = {"header": 10, "Meet 1": 11, "Meet 2": 12, "Meet 3": 13}
        self.data["Meet 1"]["no"] = ["1"]
        messages = {n: SimpleNamespace(edit=AsyncMock()) for n in range(10, 14)}
        channel = SimpleNamespace(fetch_message=AsyncMock(side_effect=lambda mid: messages[mid]),
                                  send=AsyncMock())
        self.ns["_hrsvp_resolve_channel"] = AsyncMock(return_value=channel)
        self.ns["_hrsvp_render_layout"] = AsyncMock()
        await self.real_update(object())
        channel.send.assert_not_awaited()
        self.ns["_hrsvp_render_layout"].assert_not_awaited()
        self.assertEqual(self.data["panel_message_ids"], {"header": 10, "Meet 2": 11, "Meet 3": 12, "Meet 1": 13})
        self.assertEqual(self.data["Meet 1"]["no"], ["1"])
        self.assertEqual(messages[11].edit.call_args.kwargs["view"].children[0].day, "Meet 2")

    async def test_detailed_card_preserves_data_and_bounds_long_legacy_responses(self):
        self.data["Meet 3"]["yes"] = [
            {"uid": str(i), "ts": 3000, "theme": "@everyone " + "X" * 5000}
            for i in range(30)]
        self.data["Meet 3"]["maybe"] = [{"uid": "40", "day": "Sunday evening"}]
        self.data["Meet 3"]["no"] = ["50", "51"]
        before = copy.deepcopy((self.data, self.schedule))
        embed = self.ns["_hrsvp_build_meet_embed"]("Meet 3")
        self.assertIn("Hosting proposals", embed.title)
        self.assertIn("Needs assignment", embed.description)
        self.assertIn("+27 more", embed.fields[0].value)
        self.assertIn("Sunday evening", embed.fields[1].value)
        self.assertIn("Host 50", embed.fields[2].value)
        self.assertNotIn("@everyone", str(embed.to_dict()))
        self.assertTrue(all(len(field.value) <= 1024 for field in embed.fields))
        self.assertLess(len(embed), 6000)
        self.assertEqual((self.data, self.schedule), before)
        self.ns["_hrsvp_save"].assert_not_called()

    async def test_my_status_matches_reminders_and_keeps_proposals_private(self):
        self.data["Meet 3"]["yes"] = [
            {"uid": "2", "day": "PRIVATE_OTHER_DAY", "time": "PRIVATE_OTHER_TIME",
             "theme": "PRIVATE_OTHER_THEME"},
        ]
        before = copy.deepcopy((self.data, self.schedule))
        interaction = self.interaction()
        button = self.ns["_HrsvpMyStatusBtn"]()
        self.assertEqual(button.custom_id, "hrsvp_my_status")
        await button.callback(interaction)
        payload = interaction.response.send_message.await_args
        message = payload.args[0]
        summary = message.split("\n")[1]
        self.assertIn("Still need your answer for:** Meet 3", summary)
        self.assertNotIn("Meet 1", summary)  # past
        self.assertNotIn("Meet 2", summary)  # confirmed
        self.assertNotIn("PRIVATE_OTHER_", message)
        self.assertTrue(payload.kwargs["ephemeral"])
        self.assertFalse(payload.kwargs["allowed_mentions"].users)
        self.assertEqual((self.data, self.schedule), before)
        self.data["Meet 3"]["maybe"] = ["1"]
        interaction = self.interaction()
        await button.callback(interaction)
        self.assertIn("No remaining unconfirmed meets need your response",
                      interaction.response.send_message.await_args.args[0])

    async def test_my_status_preserves_existing_access_and_private_responses(self):
        self.data["Meet 3"]["yes"] = [
            {"uid": "2", "day": "PRIVATE_OTHER_DAY", "time": "PRIVATE_OTHER_TIME",
             "theme": "PRIVATE_OTHER_THEME"},
        ]
        for roles in ((), (10,), (20,)):
            interaction = self.interaction(roles=roles)
            await self.ns["_HrsvpMyStatusBtn"]().callback(interaction)
            payload = interaction.response.send_message.await_args
            self.assertTrue(payload.kwargs["ephemeral"])
            self.assertIn("Your current availability", payload.args[0])
            self.assertNotIn("PRIVATE_OTHER_", payload.args[0])
            self.assertFalse(payload.kwargs["allowed_mentions"].everyone)

    async def test_my_status_bounds_long_proposals_and_duplicate_legacy_entries(self):
        for day in self.days:
            self.data[day]["yes"] = [
                {"uid": "1", "day": "@everyone" * 1000, "time": "TBD",
                 "theme": "X" * 10000},
            ] * 20
            self.data[day]["maybe"] = [{"uid": "1", "day": "X" * 10000}]
        interaction = self.interaction()
        await self.ns["_HrsvpMyStatusBtn"]().callback(interaction)
        payload = interaction.response.send_message.await_args
        self.assertLessEqual(len(payload.args[0]), 2000)
        self.assertEqual(payload.args[0].count("Proposed:"), 3)
        self.assertFalse(payload.kwargs["allowed_mentions"].everyone)

    async def test_empty_closed_card_explains_why_responses_are_closed(self):
        before = copy.deepcopy((self.data, self.schedule))
        embed = self.ns["_hrsvp_build_meet_embed"]("Meet 1")
        fields = {field.name: field.value for field in embed.fields}
        self.assertIn("Past · Responses closed", embed.description)
        self.assertNotIn("Your availability", fields)
        self.assertIn("scheduled start time has passed", fields["Responses closed"])
        self.assertIn("Staff Tools", fields["Responses closed"])
        self.assertNotIn("Choose Available", str(embed.to_dict()))
        self.assertEqual((self.data, self.schedule), before)
        self.ns["_hrsvp_save"].assert_not_called()

    async def test_empty_open_card_keeps_response_instructions(self):
        embed = self.ns["_hrsvp_build_meet_embed"]("Meet 2")
        fields = {field.name: field.value for field in embed.fields}
        self.assertEqual(fields["Your availability"], "Choose Available, Maybe, or Unavailable below.")
        self.assertNotIn("Responses closed", fields)

    async def test_empty_reopened_card_keeps_response_instructions(self):
        self.data["response_reopen"] = {
            "Meet 1": {"week": self.ns["_hrsvp_week_key"](), "ts": 900},
        }
        embed = self.ns["_hrsvp_build_meet_embed"]("Meet 1")
        fields = {field.name: field.value for field in embed.fields}
        self.assertIn("Past · Reopened by staff", embed.description)
        self.assertIn("Choose Available", fields["Your availability"])
        self.assertNotIn("Responses closed", fields)









if __name__ == "__main__":
    unittest.main()
