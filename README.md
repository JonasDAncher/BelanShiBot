# Belan Shi Bot

Just a small Discord bot, meant to organise WoW m+ runs for my guild.

It has a few extra features, such as assigning roles, and even a quiz. However, the latter has questions specific to our guild, and is restricted to only work on our server.

Feel free to knick it, or even make pull requests.

# Setup
On a Debian/Ubuntu server:

```bash
git clone https://github.com/JonasDAncher/BelanShiBot.git
sudo BelanShiBot/scripts/install.sh
```

The script installs Python and MariaDB, the bot's packages, creates `.env` (it asks for the bot token and, optionally, your Discord user ID for problem DMs), sets up the database and starts the bot as the `belanshibot` service. Run it again any time, e.g. after `git pull` to update: it keeps your settings and data. Which commands go to which servers is set in `servers.toml`.

# How to use.

The bot has two commands; [/key](#key) and [/roles](#roles).

## Key
The /key command is the main command. It is what users can start a group with. All 6 fields are optional.\
![The key message](/readme_pictures/key_normal.jpg)
![Required fields](/readme_pictures/command_menu.jpg)

### Fields

- `dungeon-name` should reflect the dungeon the group was created to run. While typing, the current season's Mythic+ dungeons are suggested (short names like `sd` or `uld` work too), but any text is accepted to better reflect any servers potential colloquialisms. Left empty, the run is for **any dungeon**. The list lives in `content.py` (`MYTHIC_PLUS_DUNGEONS`).

- `key-level` should reflect the level of the key being run. Left empty, or 99 or higher, it shows up as `any`.

- `tank` can be set to `0` to indicate that the Tank role is reserved, or left blank to reflect an open tank spot. If set to `0`, no ping will be sent to the Tank role.

- `healer` can be set to `0` to indicate that the Healer role is reserved, or left blank to reflect an open Healer spot. If set to `0`, no ping will be sent to the Healer role.

- `dps` can be set to `0`, `1`, `2`, or `3` to indicate how many DPS roles are reserved, if left blank then it's equal to writing `0`. If set to `0`, no ping will be sent to the DPS role.

- `time` should be used to indicate at what time the key run start. This field has no restrictions, no time convertions, and no checks.

## Key buttons
The resulting message has 6 buttons: `TANK`, `HEALER`, `DPS` and `FLEX` on the first row, `CANCEL` and `LOCK RUN` below.

### Role Buttons
The first three are the role buttons, which users can clicked to sign up for that role. When clicked, the run message is updated to reflect the choice, and the user receives an ephemeral confirmation message.\
![Cicked Tank role](/readme_pictures/press_tank.jpg)\
![Button response](/readme_pictures/button_response.jpg)

If a user clicks any button they already have signed up for, they are removed from the role, and receive an empheral confirmation message. If a user that is signed as any role, clicks any *other* role button, they will be swapped to that role, and, again, receive an ephemeral confirmation message.

You cannot sign up as filled roles.

If they key as created with a role completely filled, the associated button will be greyed out, and cannot be clicked. (Note the DPS button)\
![Reserved roles](/readme_pictures/reserved_roles.jpg)

### Flex
`FLEX` switches Flex mode on or off for the person pressing it (a private message confirms it, with a `Disable flex` button). While it's on, the role buttons add or remove roles you can play. Holding two or more roles shows you as ♾️ *(Flex)* in each of them.

- Anyone signing up normally can take a Flex spot, as long as the Flex player keeps another role. Someone holding one role is never bumped, so a Flex sign-up always keeps a spot. In DPS, the Flex player who joined last loses their spot first.
- A Flex player can't take a spot from anyone.
- With Flex mode off, pressing a role button signs you up for just that role and drops your other roles.
- The group only counts as full when every spot is taken by a different person.

### Cancel & Lock run/Un-lock run
The following 2 buttons will cancel a run, and lock a run respectively. 

The `CANCEL` button will delete the run message completely.\
![Cancelled run](/readme_pictures/run_cancelled.jpg)

The `LOCK RUN` button will "lock" the run, disabling the role buttons, and send a message pinging all signed up users.\
![Locked run](/readme_pictures/run_locked.jpg)

Once a run has been locked, the `LOCK RUN` button will change into `UN-LOCK`. This button allows the run starter to un-lock the run, allowing users to interact with the role buttons again. 

Groups are saved in the database, so they keep working after a bot restart. After 12 hours, a group's buttons are removed silently.

## Roles
The /roles command allows any user to enable and disable /key role pings.\
![Roles](/readme_pictures/roles.jpg)

The response message has three buttons, one for each role. Clicking any of them will either enable or disable role pings, depending on whether the user has them "turned" on or off already. An ephemeral confirmation message is sent to the user.\
![Disabled tank](/readme_pictures/disabled_tank.jpg)
## Event
`/event create` (no options) opens a private draft where you fill in the title, description, date & time and duration, with a preview of the post. **Publish** posts it in the channel you used the command in. People sign up with `Attending` or `Tentative`; pressing your own choice again removes you. Times show in everyone's own time zone.

When the event starts, everyone marked Attending is pinged; when it ends, the buttons are removed. The creator and admins can edit, cancel or delete it with `Options`.

Admins can always create events. They choose one role whose members can create events too with `/event config role` (pick it from the list); `/event config clear` removes it again (then only admins can).

## Tests
The `tests/` folder checks the bot's logic with faked Discord objects (nothing is sent to Discord). Create the separate test database once with `sudo scripts/setup-database.sh --test`, then run `venv/bin/python tests/run_all.py`. The tests only ever use a database whose name ends in `_test`.
