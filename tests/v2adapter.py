"""Test helper: lets the raid tests read a newer-format (LayoutView) sign-up as if it were the old embed.

Title, description, fields (requirements + 3 role lists), footer and colour are taken from the text blocks, and
`view.children` becomes the buttons from the action rows (None if there are none), like before.
"""
from types import SimpleNamespace

import discord
from discord import ui


def convert(view):
    texts, buttons, colour = [], [], None
    for item in view.children:
        if isinstance(item, ui.Container):
            colour = item.accent_colour
            for sub in item.children:
                if isinstance(sub, ui.TextDisplay):
                    texts.append(sub.content)
        elif isinstance(item, ui.ActionRow):
            buttons += list(item.children)
        elif isinstance(item, ui.TextDisplay):
            texts.append(item.content)
    title = texts[0].lstrip("# ").strip("*")
    embed = discord.Embed(title=title, description=texts[1], colour=colour)
    for block in texts[2:]:
        if block.startswith("-# "):
            embed.set_footer(text=block[3:])
            continue
        name, _, value = block.partition("\n")
        embed.add_field(name=name.lstrip("# ").strip("*"), value=value)
    return embed, (SimpleNamespace(children=buttons) if buttons else None)


def install(ns):
    FakeMessage, FakeChannel, Response = ns.get("FakeMessage"), ns.get("FakeChannel"), ns.get("Response")
    if FakeMessage is not None:
        orig_init, orig_edit = FakeMessage.__init__, FakeMessage.edit

        def init(self, channel, mid, content=None, embed=None, view=None, **kw):
            if isinstance(view, ui.LayoutView):
                self.layout = view
                embed, view = convert(view)
            orig_init(self, channel, mid, content, embed, view, **kw)

        async def edit(self, *, view=discord.utils.MISSING, **kw):
            if isinstance(view, ui.LayoutView):
                self.layout = view
                embed, view = convert(view)
                kw["embed"] = embed
            return await orig_edit(self, view=view, **kw)

        FakeMessage.__init__, FakeMessage.edit = init, edit
    if Response is not None:
        orig = Response.edit_message

        async def edit_message(self, *, content=None, view=None, embed=None):
            # A raid sign-up (box + buttons, no text above the box); drafts are handled by install_drafts
            if isinstance(view, ui.LayoutView) and not any(isinstance(c, ui.TextDisplay) for c in view.children):
                embed, _ = convert(view)
                self.inter.embed = embed
            return await orig(self, content=content, view=view, embed=embed)

        Response.edit_message = edit_message


# ---------- Private drafts (raid builder/editor) in the newer format ----------
def flat(view):
    """All buttons of a view, old or new format."""
    if isinstance(view, ui.LayoutView):
        return [b for row in view.children if isinstance(row, ui.ActionRow) for b in row.children]
    return list(view.children)


def describe(view):
    """(header text above the box, box as an embed, has buttons) for a newer-format message."""
    header = next((c.content for c in view.children if isinstance(c, ui.TextDisplay)), None)
    box = next((c for c in view.children if isinstance(c, ui.Container)), None)
    embed = None
    if box is not None:
        only_box = ui.LayoutView()
        only_box.add_item(box)
        embed, _ = convert(only_box)
    rows = any(isinstance(c, ui.ActionRow) for c in view.children)
    return header, embed, rows


def _translate(content, view, embed):
    """Map a newer-format draft to what the old tests expect: (content, view or None, embed)."""
    if isinstance(view, ui.LayoutView) and any(isinstance(c, ui.TextDisplay) for c in view.children):
        header, box_embed, rows = describe(view)
        return (content if content is not None else header), (view if rows else None), box_embed
    return content, view, embed


def install_drafts(ns):
    Response, Interaction = ns["Response"], ns["Interaction"]
    orig_send, orig_edit = Response.send_message, Response.edit_message

    async def send_message(self, content=None, *, view=None, embed=None, **kw):
        content, view, embed = _translate(content, view, embed)
        return await orig_send(self, content, view=view, embed=embed, **kw)

    async def edit_message(self, *, content=None, view=discord.utils.MISSING, embed=discord.utils.MISSING):
        if isinstance(view, ui.LayoutView) and any(isinstance(c, ui.TextDisplay) for c in view.children):
            content, view, embed = _translate(content, view, embed)
        return await orig_edit(self, content=content, view=view, embed=embed)

    async def followup(self, content=None, *, view=None, embed=None, **kw):
        content, view, embed = _translate(content, view, embed)
        self.shown, self.embed = (content, view), embed
        return SimpleNamespace(id=0, delete=lambda *a, **k: None)

    async def edit_original_response(self, *, content=None, view=None, embed=None):
        content, view, embed = _translate(content, view, embed)
        self.shown, self.embed = (content, view), embed

    Response.send_message, Response.edit_message = send_message, edit_message
    Interaction._followup, Interaction.edit_original_response = followup, edit_original_response
