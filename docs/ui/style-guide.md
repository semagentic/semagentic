# Semagentic UI style guide

Use the **Agent** tab as the reference for task editing. Open the neighboring
tab at the same width and zoom before designing a new control. A person
switching tabs should recognize how to edit a value, pick a model and tell
when a change has taken effect.

The editor uses [app.css](../../semagentic/web/app.css) for shared styles,
[workflow.js](../../semagentic/web/workflow.js) for task and channel controls,
[icons.js](../../semagentic/web/icons.js) for icons and
[theme.js](../../semagentic/web/theme.js) for theme selection. Reuse these
components and tokens. Keep page-specific CSS focused on layout.

Use **admin** for the person configuring a workflow and **visitor** for
someone interacting with the running workflow. **Workflow author** is another
name for the admin. Use the same terms in labels, help text and errors.

## Choose the right component

| Content | Pattern | Example |
| --- | --- | --- |
| Page title | `panelHeader` with the sidebar icon and a title, followed by optional actions | Channels, History, Errors |
| Short task property | `.prop-grid` containing `.prop-card`, an icon and `.prop-card-label`, then a full-width `.prop-input` | Agent model, Interaction, profile size |
| Model choice | `modelPickerHtml` and `wireModelPicker` | Agent and Compaction model pickers share groups, recent models and the local model editor |
| Editable choice | Keep the input, `.combobox-toggle` and `.combobox-options` in one positioned wrapper. Allow typing, arrow keys, Enter and Escape. | Visitor account and schedule time zone |
| Prompt or instructions | `.field` with an icon, `.field-label` and `.field-textarea.auto-textarea` | System prompt and memory instructions |
| System collection | `panelHeader` with a refresh action, then a section heading with the item count and a list or a short empty state | Visitors |
| Channel or system preference | `.panel-hdr` and `.panel-card` with `.settings-row`, `.settings-key` and `.settings-val` | Channel settings |
| Action | `.btn` for named actions, `.icon-btn` for familiar compact actions, `.link-btn` for a secondary choice | Run now, Refresh visitors, Use default |

A setting inside a task belongs to the task layout even when the project
stores its value. Keep the same labels and controls for the same action across
tabs. Use the existing chat bubble icon for Chat server in lists, headers
and status rows.

## Type and color

- Use the bundled Inter face through `--font-sans` for controls and prose.
  Task property labels use 13px with a 15px icon. Property values use 15px
  at weight 500. Inherit these from the shared classes.
- Use `--font-mono` (JetBrains Mono) for editable prompts, code and technical
  identifiers. Prompt fields use 14px text with a 1.5 line height.
- Use `--text-primary` for values, `--text-secondary` for explanatory text,
  `--text-muted` for metadata and empty states, and `--text-label` for labels.
  Use the existing accent, success, warning and danger tokens for state.
  Pair color with text or an icon.
- Use the shared surface, border, radius and focus styles. Define new colors
  in both theme palettes in `app.css`. Keep fonts and icons local.

## Layout and behavior

- Align related properties in a grid with the shared 8px gap and 8px by
  10px card padding. Leave 14px between field groups. Put labels directly
  above their controls and use sentence case.
- Keep required choices visible. A required schedule always shows timing
  controls. Show dependent fields only when applicable, such as the weekday
  for a weekly schedule. Hide actions that a task cannot use. For temporarily
  unavailable actions, explain how to enable them.
- Use a sensible default. Make inherited values follow their source until
  the admin overrides them and offer a way to return to the default.
  Use `formatCount` and `parseCount` together for grouped whole numbers.
- Size settings-page selectors to their choices. Keep a related action beside
  its input and let the pair wrap on narrow screens. For task grids, use the
  available panel width to decide when to stack cards. Check long names,
  time zones and local model IDs.
- Associate labels with inputs. Give icon-only controls an accessible name and
  tooltip. Preserve keyboard navigation, visible focus, typed text and scroll
  position while data refreshes. Show errors through `errorText` and clear
  stale validation when the underlying setting changes.

## Apply the patterns across pages

- **Agent and Memory** share property cards and prompt fields. Preserve the
  Agent tab's model menu, field sizes and label alignment. Keep optional
  **Compaction instructions** visible with the schedule.
- **Graph, Documents and Code** share the same card surfaces. Let diagrams
  and file contents scroll inside their panes. Use the standard property
  input styling for file registration, search and embedding controls.
- **Documents and Visitors** share the resizable file tree, Markdown preview
  and raw text view. Use `documentPane` and `paintDocument` for the reader.
  Show only file content in the document body. Put empty indicators in the
  file list and explanations in tooltips. Keep the visitor's profile above
  the filtered facts and stack the list above the reader in narrow panels.
- **Schedule and Test** use the task label style. Keep timing controls and
  actions together where space permits. Use monospace for test data and
  the sans-serif face for a conversation.
- **Sidebar server controls** use a full-width blue button for **Start server**
  and **Stop server**. For a running built-in Chat server, place a full-width
  light green **Open chat …** split button with white text above **Stop server**.
  The ellipsis always opens the chat options. With
  memory off, the main action opens the shared URL when available
  and the local preview otherwise. Pair **Local only** with **Open chat** and **Remote access**
  with **Address** and **Start sharing** in the dialog. With memory on, use the same two
  rows as radio choices above a single visitor sign-in form. Default to
  **Local only**. Show the delay notice only for **Remote access**. Keep
  **Stop sharing** visible while a tunnel is active. Highlight **Create
  sign-in link** in green until a link is available for the selected
  connection, then highlight **Open chat**. The sidebar's main action opens
  that link or, if none is valid, the same dialog as the ellipsis. Pair
  **Open chat** with a neutral **Copy link** button. Give **Stop sharing**
  its own line under **Remote access**. For an anonymous shared link,
  align its left edge with the URL field above it.
- **Chat server channel settings** offer **Remote access** whenever
  **Built-in** hosting is selected. For a link prepared before startup,
  show a note that visitors can chat once the server starts. With memory on, use the
  same **Visitor sign-in** form for remote links. Pair the read-only URL
  with **Copy link** alone. Keep **Open chat** and the local preview in
  the sidebar and dialog. Both surfaces share the current remote link.
- **Remote access** uses the same **Address** selector on the channel
  page and in chat options. **Temporary** is the initial choice. For
  **Permanent**, show the hostname and the account owner's responsibility
  for charges. Separate authorization and **Finish setup** from **Start
  sharing**. Show **Disconnect** only when the saved address is offline.
  When an action needs a client download, show a confirmation with the
  client, provider, version and install location. Give **Cancel** initial
  focus. Cancel and Escape keep the underlying chat options and draft.
- **Link lifetime** offers **24 hours** (default), **48 hours** and **72 hours**.
  Share the selection between the dialog and channel page. With memory off,
  place the dropdown beside **Start sharing** for temporary addresses only. Show
  the expiry in local time while sharing is active. With memory on, pair
  the dropdown with the account field under **Visitor sign-in**. If the
  selection differs from the current link's lifetime, explain that it applies
  to a new link. Keep the create and revoke buttons together when space allows.
- **Workflow settings, Channels, MCP servers, Allowed hosts and System
  settings** use labeled rows. The same input styles apply throughout.
  Stack the label above the value when the panel is narrower than 560px.
  Let long technical values wrap or scroll within their own control.
- **Visitors, History and Errors** share the page heading and panel spacing.
  Group Visitors and History under System. Show Visitors only when the project
  has a saved fact or a nonempty profile. Keep Errors under Workflow.
  Visitors shows editable profiles and read-only facts. Keep the trash icon
  for the entire visitor beside the fact count.
  Use keyboard-accessible list items for conversations and show error text
  that wraps. History shows transcripts with filtering, copy and controls
  to end a chat or stop a run. Keep message entry and calls in the Chat viewer
 and in each task's **Test** tab.
  For **sign-in and dialogs**, keep primary and destructive
  actions distinct and allow buttons to wrap.
- **Chat viewer and the demo page** ship independently of the editor.
  Match the editor's surfaces, message colors, spacing and font stacks
  within the chat script's shadow root. Default to the device theme and use
  system fonts when Inter or JetBrains Mono is unavailable. Preserve
  `data-color` overrides. The widget must work without requesting any
  assets from the editor or changing styles on the host website.
  On the standalone page, label replies with the interactive task's name
  as written in the workflow. Place **Chat settings** with the copy and
  sign-out actions. Use labelled selects in a native modal, with immediate preview,
  **Reset settings** and **Done**. Show the Semagentic server version in
  an **About** section just above those buttons. Use one footer action. Text chats show
  **End this chat**. Voice chats show **Call**, which changes to **Hang up**
  during a call. Hanging up ends the chat. Keep the call status visible and
  allow the footer to wrap.
  In both chat clients, center the consent card and label it with the
  shield and **Consent request**. Give **Yes, continue** and **No** equal
  weight and stack them in a narrow panel. Keep focus on the card until
  the visitor navigates to the **Chat settings** link or a choice.
  Opening settings leaves the request unanswered.
  Reserve one line above the message box for a short activity label in
  secondary text. Wait 500 ms before showing it and allow 1.5 seconds
  between changes. Animate only the ellipsis and respect reduced motion.
  Clear the label immediately when a reply starts or the request ends.
  Keep it separate from errors and the copyable conversation.
  Start with the conversation centered. Keep **Open interactive map** and
  the Mapbox connection notice in the reply. Open one viewer pane to the
  left of chat, or above it on narrow screens. Highlight the active reply.
  Let visitors drag the divider or focus it and use the arrow keys. Preserve
  the draft and call controls while opening, closing or switching maps.
  Group **Fit map**, the style selector, **Expand**, **Fullscreen** and
  **Close viewer** in the pane toolbar outside the frame. Keep attribution
  visible below the map, including in fullscreen mode. Leave route text
  readable if the map fails to load.

## User guide illustrations

Use the Excalidraw style for screen drawings in the [user guide](../user/users.md),
[Quick start](../user/quickstart.md) and [playbooks](../../playbook/README.md).
Match the [existing illustrations](../user/images/) with handwritten labels,
hand-drawn outlines and lightly hatched highlights.
In the capture stylesheet, use Excalifont for both `--font-sans` and
`--font-mono` so filenames and document previews match the controls.
Keep the editor's own font settings unchanged.

Capture the running app at the step the reader is following. Keep the actual
layout, controls, values and visible text. Never substitute lines or other
placeholders for text. Use sample data safe to publish. Check the result
against the same screen at the same window size and zoom. In the Graph tab,
the size of the tasks and connections must match the displayed zoom percentage.

## Verify a change

Compare the edited screen with its reference in light and dark themes, at a
wide desktop size and in a narrow panel. Check focus order, wrapping, empty
states and disabled actions. Exercise the actual save and reload path,
including inherited and overridden values. Update the relevant browser tests
under [tests](../../tests/) and the [user guide](../user/users.md) for changed
behavior. Update this guide when introducing a shared UI pattern.
