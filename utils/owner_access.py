"""Shared checks for the Discord server owner.

This affects authorization only. It does not grant the bot account additional
Discord permissions, and it does not bypass explicit activity pause controls.
"""
from discord.ext import commands


def is_server_owner(member) -> bool:
    guild = getattr(member, "guild", None)
    user_id = getattr(member, "id", None)
    return guild is not None and user_id is not None and guild.owner_id == user_id


def has_any_role_or_server_owner(*roles):
    """Prefix-command role gate that preserves role checks for every non-owner."""
    allowed = tuple(roles)

    async def predicate(ctx):
        if ctx.guild is None:
            raise commands.NoPrivateMessage()
        if is_server_owner(ctx.author):
            return True
        member_roles = getattr(ctx.author, "roles", ())
        for requested in allowed:
            if any(
                role.id == requested if isinstance(requested, int)
                else role.name == requested
                for role in member_roles
            ):
                return True
        raise commands.MissingAnyRole(list(allowed))

    return commands.check(predicate)
