# Belan Shi Bot

Just a small Discord bot, meant to organise WoW m+ runs for my guild.

It has a few extra features, such as assigning roles, and even a quiz. However, the latter has questions specific to our guild, and is restricted to only work on our server.

Feel free to nick it, or even make pull requests.

# Setup
On a Debian/Ubuntu server:

```bash
git clone https://github.com/JonasDAncher/BelanShiBot.git
sudo BelanShiBot/scripts/install.sh
```

The script installs Python and MariaDB, the bot's packages, creates `.env` (it asks for the bot token and, optionally, your Discord user ID for problem DMs), sets up the database and starts the bot as the `belanshibot` service. Run it again any time, e.g. after `git pull` to update: it keeps your settings and data. Which commands go to which servers is set in `servers.toml`.

# How to use.

The bot has 4 commands; [/key](#key), [/raid](#raid), [/roles](#roles), and [/event](#event). There's also `/quiz`, which is currently only on the test server (its questions are about our guild).

## Key
The /key command is the main command. It is what users can start a group with. All 6 fields are optional.\
![The key message](/readme_pictures/key_normal.jpg)
![Required fields](/readme_pictures/command_menu.jpg)

### Fields

- `dungeon-name` should reflect the dungeon the group was created to run. While typing, the current season's Mythic+ dungeons are suggested (short names like `sd` or `uld` work too), but any text is accepted to better reflect any servers potential colloquialisms. Left empty, the run is for **any dungeon**. The list lives in `content.py` (`MYTHIC_PLUS_DUNGEONS`).

- `key-level` should reflect the level of the key being run. Left empty, or 99 or higher, it shows up as `any`.

- `tank` can be set to `0` to indicate that the Tank role is reserved, or left blank to reflect an open tank spot. If set to `0`, no ping will be sent to the Tank role.

- `healer` can be set to `0` to indicate that the Healer role is reserved, or left blank to reflect an open Healer spot. If set to `0`, no ping will be sent to the Healer role.

- `missing-dps` can be set to `0`, `1`, `2`, or `3` to indicate how many DPS are still needed; the rest are reserved. Left blank, it's equal to writing `3` (all DPS needed). If set to `0`, no ping will be sent to the DPS role.

- `time` should be used to indicate at what time the key run start. This field has no restrictions, no time conversions, and no checks.

## Key buttons
The resulting message has 6 buttons: `TANK`, `HEALER`, `DPS` and `FLEX` on the first row, `CANCEL` and `LOCK RUN` below.

### Role Buttons
The first three are the role buttons, which users can click to sign up for that role. When clicked, the run message is updated to reflect the choice.\
![Cicked Tank role](/readme_pictures/press_tank.jpg)\

If a user clicks any button they already have signed up for, they are removed from the role. If a user that is signed up as any role clicks any *other* role button, they will be swapped to that role. The message itself shows the change; only when something goes wrong (for example a full role) does the user get a short private message.

You cannot sign up to filled roles.

If a key was created with a role completely filled, the associated button will be greyed out, and cannot be clicked. (Note the DPS button)\
![Reserved roles](/readme_pictures/reserved_roles.jpg)

### Flex
`FLEX` switches Flex mode on or off for the person pressing it (a private message confirms it, with a `Disable flex` button). While it's on, the role buttons add or remove roles you can play. Holding two or more roles shows you as "♾️ *Username **(Flex)***" in each of them.

![Flex enabled](/readme_pictures/flex_enabled.jpg)

- Anyone signing up normally can take a Flex spot, as long as the Flex player keeps another role. Someone holding one role is never bumped, so a Flex sign-up always keeps a spot. In DPS, the Flex player who joined last loses their spot first.
- A Flex player can't take a spot from anyone.
- While signed up to multiple roles as Flex, pressing any role button—with Flex mode off—signs you up for just that role and drops your other roles.
- The group only counts as full when every spot is taken by a different person.

![Flex role](/readme_pictures/flex_role.jpg)

### Cancel & Lock run/Un-lock run
The following 2 buttons will cancel a run, and lock a run respectively. 

The `CANCEL` button will delete the run message completely.

The `LOCK RUN` button will "lock" the run, disabling the role buttons, and send a message pinging all signed up users.\
![Locked run](/readme_pictures/run_locked.jpg)

Once a run has been locked, the `LOCK RUN` button will change into `UN-LOCK`. This button allows the run starter to un-lock the run, allowing users to interact with the role buttons again. 

Groups are saved in the database, so they keep working after a bot restart. After 12 hours, a group's buttons are removed silently.
## Raid
The `/raid` command suite is intended to cover all needs for a repeating, scheduled raid event in the Discord server.

![Raid normal](/readme_pictures/raid_normal.jpg)

Similarly to a key run, there will be role buttons attached to the post. Clicking any will sign the user up to that role. Clicking it again removes the user. Clicking a different role swaps to that role. There is currently no option to sign up to raids as Flex.

### Raid Create
Calling `/raid create` will create an ephemeral message, that can be used to setup a raid. It has a number of buttons, that is used to fill in a section of the raid event post.

* The **Title** button will open a modal, where a title can be written.

![Raid title](/readme_pictures/raid_title.jpg)
* The **Description** button will open a modal where a description can be set.

![Raid description](/readme_pictures/raid_description.jpg)
* The **Date & time** button will open a modal where the date and time can be set. They will appear to any user as the respective time in the user's timezone.

![Raid time and date](/readme_pictures/raid_time_and_date.jpg)
* The **Repeats on** button will open a modal where the raid days can be set.

![Raid repeat](/readme_pictures/raid_repeat.jpg)
* The **Duration** button will open a modal where a raid duration can be set.

![Raid duration](/readme_pictures/raid_duration.jpg)
* The **Item level** button will open a modal where a minimum item level can be set.

![Raid item level](/readme_pictures/raid_item_level.jpg)
* The **Enchants** button will toggle enchants to be required.
* The **Consumables** button will toggle consumables to be required.

![Raid toggles](/readme_pictures/raid_toggles.jpg)

* Finally, the **Publish** button posts the raid, and the **Discard** button throws the draft away. **Publish** stays greyed out until the required fields (title, description, date & time and repeat days) are filled in.

![Raid finish](/readme_pictures/raid_publish_discard.jpg)

![Raid create](/readme_pictures/raid_create.jpg)

Once a raid has been published, a publicly visible post is posted in the channel the command was used in. Members can then use the role buttons to sign up. Anyone who can see the message can sign up, so be mindful where it's posted if only a limited number of people are invited.

![Raid published](/readme_pictures/raid_published.jpg)

If you are allowed to post raids, you can use the **Options** button. Doing so will give you 4 options.

* The **Edit raid** button will show an ephemeral message, with buttons to edit all the fields of the post.
* The **Skip this one** button will cancel the next date of the raid, ping everyone signed up for it, and post the sign-up for the date after.

  While a raid is running, this button is replaced by **End raid**, which ends the running raid early and posts the sign-up for the next date.
* The **Cancel raid** button will permanently cancel this and all scheduled instances of this raid, pinging all sign ups letting them know it was cancelled.
* The **Delete raid** button will permanently delete this and all scheduled instances of this raid, pinging **no one**. A silent delete.

![Raid options](/readme_pictures/raid_options.jpg)

A raid in progress is shown with a green edge, and green icon at the title. Members can still sign up to an *in-progress raid*.

![Raid in progress](/readme_pictures/raid_in_progress.jpg)

### Raid Setup
`/raid setup` lets admins set the server's time zone and which role (besides admins) can create and manage raids. It's optional: until it's used, only admins can create raids, and times are in Copenhagen time.\
![Raid setup](/readme_pictures/raid_setup.jpg)

### Raid List
Calling `/raid list` will list all the raids currently set up on the respective server.\
![Raid list](/readme_pictures/raid_list.jpg)

### Raid Delete
Calling `/raid delete` will delete a given raid currently set up on the respective server. This can only be called by admins and the role selected with `/raid setup`.\
![Raid delete](/readme_pictures/raid_delete.jpg)

### Raid Edit
Calling `/raid edit` will enable editing any field of a given raid on the respective server. This can only be called by admins and the role selected with `/raid setup`.

### Raid repost
Calling `/raid repost` will repost a given raid on the respective server at the bottom of the chat history, in case it was pushed up by messages. This can only be called by admins and the role selected with `/raid setup`.

## Roles
The /roles command allows any user to enable and disable /key role pings.\
![Roles](/readme_pictures/roles.jpg)

The response message has three buttons, one for each role. Clicking any of them will either enable or disable role pings, depending on whether the user has them "turned" on or off already. An ephemeral confirmation message is sent to the user.\
![Disabled tank](/readme_pictures/disabled_tank.jpg)
## Event
`/event create` (no options) opens a private draft where you fill in the title, description, date & time and duration, with a preview of the post. **Publish** posts it in the channel you used the command in. People sign up with `Attending` or `Tentative`; pressing your own choice again removes you. Times show in everyone's own time zone. The setup is very similar to [raid create](#raid-create), with only the **Title**, **Description**, **Date & time** and **Duration** buttons.\
![Event create](/readme_pictures/event_create.jpg)\
![Event publish](/readme_pictures/event_published.jpg)

When the event starts, everyone marked Attending is pinged; when it ends, the buttons are removed. The creator and admins can edit, cancel or delete it with `Options`.

Admins can always create events. They choose one role whose members can create events too with `/event config role` (pick it from the list); `/event config clear` removes it again (then only admins can).
## Tests
The `tests/` folder checks the bot's logic with faked Discord objects (nothing is sent to Discord). Create the separate test database once with `sudo scripts/setup-database.sh --test`, then run `venv/bin/python tests/run_all.py`. The tests only ever use a database whose name ends in `_test`.
