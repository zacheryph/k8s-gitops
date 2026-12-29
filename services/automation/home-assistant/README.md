# Home Assistant configuration from Git

Each `*.yaml` file here listed in [the group kustomization](../kustomization.yaml)
is a [Home Assistant package](https://www.home-assistant.io/docs/configuration/packages/),
mounted read-only at `/config/gitops`. Merging a change restarts Home Assistant.

- The file name is the package name: use letters, digits and underscores.
- Give every automation a unique `id`. Automations and scripts made in the UI
  stay in Home Assistant and keep working alongside these.
- Prefix script and helper names (`nfc_…`) so they cannot clash with ones made in
  the UI.
- Never commit credentials. Flux substitution is disabled for these files, so
  `${...}` is not replaced.
- Run `scripts/check-ha-config` before pushing. A YAML syntax error here stops
  Home Assistant from loading its configuration.

The `include-gitops` init container adds the `packages` line to
`configuration.yaml`, keeping a copy in `configuration.yaml.pre-gitops`. If that
file already has a `homeassistant:` block it is left alone, and the container
logs the line to add by hand:

```sh
kubectl logs -n automation deploy/home-assistant -c include-gitops
```

## Starting the NFC examples

`bedtime` turns off every light. `pet-fed` records the time in
`input_datetime.nfc_pet_last_fed`.

**Home Assistant tag** (any phone with the app): in the iOS app open Settings →
Companion app → NFC Tags, write a tag with the ID `bedtime` or `pet-fed`, then
tap it. Tap the notification, and allow the tag the first time.

**iOS Shortcut** (no extra tap, set up on each phone):

1. Shortcuts → Automation → **+** → **NFC**.
2. **Scan**, hold the phone to the tag, and name it.
3. Choose **Run Immediately**, then **Next** → **New Blank Automation**.
4. Add the Home Assistant action **Run Script** and pick **NFC bedtime** or **NFC pet fed**.

Use only one of the two methods on a given tag. Do not put locks, the garage
door or an alarm behind a tag.
