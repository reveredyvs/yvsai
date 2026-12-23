# Screen control

On Linux the agent can be given a **private screen**: an invisible X
display of its own, fenced by the sandbox whatever the sandbox setting
says.

- **Seeing and acting.**
  - `screen_open` starts a program on the screen.
  - `screen_look` reads its windows through the accessibility tree, or
    as a picture.
  - `screen_act` clicks, types, presses keys and drags.
- **Risky controls ask first.** Buttons that send, delete or pay put an
  approval card up. A password is typed by you into a masked prompt and
  never reaches the model.
- **`/screen watch`** opens a live view window. It opens by itself when
  the agent starts using its screen, can be resized, and shows the
  agent's pointer and clicks.
- **Sub-agents** can be given a screen of their own.
- **Hosted models need your consent** before they see a screen that is
  not fully fenced.

The X server ships with yvsai. The screen also needs `dbus-daemon`, and
applications that expose accessibility (GTK, Qt with its accessibility
bridge, LibreOffice, Chromium with `--force-renderer-accessibility`).

**Browsers on Ubuntu.** Ubuntu's AppArmor rules can refuse a browser its
own sandbox inside the fence. Chromium then exits at once with `No usable
sandbox`, and the agent is shown that line.
