# REE JCNS Editor

A Blender add-on for importing, editing and exporting RE Engine `.jcns` (joint
constraint) and `.jntexprgraph` (expression graph) files.

A `.jcns` file makes bones, blendshapes and material parameters follow the pose
of other bones. Each constraint reads a value from a source bone (rotation,
position, scale, or how far it has swung into a cone), maps it through a curve,
and applies the result to a target.

- **Edit**: a file is imported as a collection of Empties, one per constraint.
- **Bake**: pose a driver bone and the bones it drives at a few keys, and the
  add-on generates the constraints from those poses (like Set Driven Key).
- **Preview**: the constraints can be applied to an armature as Blender drivers,
  so you can pose the rig and watch them work.
- **Export**: the file is written back. Newer versions have full editing support:
  constraints can be added, deleted and re-pointed. Older versions only support
  changing values. See [Supported Games](#supported-games).

Expression graphs are node graphs for the same job; see [Expression Graphs](#expression-graphs).

## Supported Games

| JCNS version | Game | Editing |
| --- | --- | --- |
| 29, 102 | Monster Hunter Wilds | ✅ Full |
| 36 | Onimusha: Way of the Sword | ✅ Full |
| 35 | Resident Evil Requiem / PRAGMATA / MH Stories 3 | ✅ Full, requiem preview not usable yet |
| 24 | Dragon's Dogma 2 | ✏️ Values only |
| 22 | RE4 Remake / Street Fighter 6 | ✅ Full |
| 21 | Monster Hunter Rise | ✅ Full |
| 19 | RE2 / RE3 / RE7 ray-tracing updates | ✏️ Values only |
| 16 | RE Village | ✏️ Values only |
| 12 | RE3 | ✏️ Values only |
| 11 | RE2 / Devil May Cry 5 | ✏️ Values only |

- **Full**: constraints can be added, deleted and re-pointed.
- **Values only**: values can change, but constraints cannot be added or deleted.

Games with Full support can be exported as each other with *Export Version* in the
export dialog; bone names must match the target game's skeleton. v29 files are
upgraded to v102 on import.

## Supported Sections

| Section | What it does | Full | Values only | Preview |
| --- | --- | --- | --- | --- |
| Outputs | Maps a source bone's reading through a curve onto one channel of a target | ✅ Editable | ✏️ Values | ✅ |
| Curves | Keyframed curve for an Outputs entry, edited as F-Curves in the Graph Editor | ✅ Editable | 🔒 Locked | ✅ |
| Cone inputs | Reads how far a bone has swung into a cone | ✅ Editable | 🔒 Locked | ✅ |
| Multi | Pins an attachment bone to the deformed skin by skin weights | ✅ Editable ¹ | 🔒 Locked | ✅ |
| Aim | Points one bone's axis at another bone | ✅ Editable ¹ | 🔒 Locked | ✅ |
| RotExpr | Copies a bone's rotation to another bone, scaled per axis | ✅ Editable | 🔒 Locked | ✅ |
| Material | Bones drive material properties | ✅ Editable | ✏️ Hashes and transform ID | — |
| JointExprGraph | Runs an expression graph at this point of the file's order | ✅ Path, opens the graph | 🔒 Locked | — |

Fields whose in-game meaning is unknown are shown as raw numbers. Dependencies are
regenerated on export and ObjectSettings are kept as they are.

¹ Changing Multi or Aim bones requires the target armature to be set first.

## Expression Graphs

A `.jntexprgraph` is a node graph: nodes read bones, do math or follow time, and
write bones. It can make things a `.jcns` cannot, such as parts that spin, sway or
switch on and off.

- **Edit**: a file imports as a "JCNS Expression Graph" tree in Blender's node
  editor. *Open Node Tree View* in the MHWs JCNS panel opens it in a new window.
  Add nodes with Shift+A and connect them; bone inputs take bone names.
- **Preview**: *Play Preview* drives the armature by the graph. It follows the
  timeline and posing, and turning it off puts the bones back.
- **Export**: the graph is checked, then written back. An unchanged import
  exports byte for byte.

| Version | Game | Editing |
| --- | --- | --- |
| 6 | Monster Hunter Wilds | ✅ Full |

- Nodes that are game scripts (C#) keep their parameters as read; only their links
  can change, and they are not previewed.
- Node types the shipped files never use cannot be added yet.
- Node behaviour in the preview follows the game's code for the common nodes;
  docs/jntexprgraph.md lists which ones.

## Animation Bake (Experimental)

In Blender 4.3 or newer, open **RE JCNS > Animation Bake (Experimental)** in the
3D Viewport sidebar (N). This turns looping bone translations and rotations into
an editable RE Engine expression graph. Tested with Monster Hunter Wilds assets
on Blender 5.1.2.

1. Select the armature in Pose Position. Use the original game bone axes, keep
   root bones still and bone scale at one. You can use a looping Action or
   animate a constraint target. The armature itself needs no Action for a
   constrained setup. Leave the constraints and drivers in place.
2. Check the displayed range. **Use Full Animation Range** includes animation on
   the rig, its constraint targets, parents and driver inputs. Turn it off to
   use the scene range. Include the closing pose. For example, a Follow Path
   controller keyed from frame 1 through 529 at 24 FPS gives a 22-second loop,
   even when the scene plays frames 1 through 528.
3. Choose **Output** and click **Bake to JXG**. Background Blender samples the
   evaluated bones relative to their parents up to 32 times per frame on a
   copy that includes unsaved edits. Large rigs and long clips use 16, 8 or
   4 samples per frame to limit memory use. Keep the same scene, rig and
   animation sources selected until the graph is ready.

| Output | Result |
|---|---|
| **Create in Blender** (default) | Creates a new JXG collection and node tree bound to the armature. Click the tree name in the panel to open it. Save the `.blend` to keep it. |
| **Export to File** | Writes a `.jntexprgraph.6` file without adding a tree. |
| **Create and Export** | Creates the tree and writes the same graph to the chosen file. |

Starting with 0.24, the bake checks for repeated and mirrored motion, including
turns between frames. It tests shared, scaled and offset curves against the
sampled poses and compares the sizes of the encoded graphs. An axis that
cannot share a curve within tolerance keeps its own curve. Sampling more
often increases bake time and memory use.

New loop curves use a normalized 0–1 sawtooth even when excluding a legacy
TrackPhase helper. To change the speed of a loop with one shared sawtooth,
edit its period in seconds and keep the endpoints unchanged. Existing JXG
files retain their original ranges.

The original curves, constraints, drivers and Actions remain editable. The
new tree starts with preview off. Baking again preserves earlier trees and
their edits. To test a graph independently, use a separate rig without the
original animation or constraints. Export later edits with the regular JXG
export. Drivers that require custom Python code or another add-on in the
background process are unsupported.

The prefab must reference the exported graph for the intended skeleton.
The existing driver-pose bake for JCNS constraints is still available.

## JXG logic in 0.24.0

Open a JXG tree and press **N**. Use **Execution Flow & Properties** to enable
white execution ports. Set **Kind** in the selected node panel. An explicit
node (1) runs when scheduled or reached by an execution link. A pull node (5)
is evaluated on demand. The active node can be added to the start or end of
the root list and moved to an exact zero-based position. Output order is the
order of the ports. Add repeated or numbered ports for advanced cases. A
conditional target that is also a root still runs unconditionally. Multi-entry
files keep their original groups. Use **Restore Legacy Execution Ports** if a
.blend saved by an older editor has hidden execution connections.

**Shift+A > Game Object > ExprPropertyAccessNode** supports multiple bindings.
In the sidebar, choose a component then search a property, or start with a
property name. Registered names are case-sensitive. Raw hashes start with
`0x`. Each binding gets its own slot (0–254). Target (255) accepts a
GameObject. An unconnected Target reads the host. A constant on a writable
input can run at initialization, even if its branch is inactive. Use a data
link for conditional writes. Disconnect a port and clear its constant before
removing it or changing its type. The optional UTF-8 CSV uses columns
`component,property,read,write`. The last two are slot type hints such as
`bool`, `object` or `float`. Leave the file path blank for the bundled Wilds
catalog. A listing does not guarantee support by the game at runtime.

### Pause a shared weapon clock while sheathed

1. On an ordinary bake with one SawToothWave feeding KeyFrameCurve nodes
   directly, enable execution flow. Keep all original data connections.
2. Add two property readers. Set the first to `app.Weapon`, `_Owner`,
   GameObject, slot 0, Kind 1. Connect its output to Target on the second.
   Read `app.HunterCharacter`, `_IsWeaponOn`, bool, slot 2, Kind 5.
3. Add **Logic & Flow > ExeFlowCtrlIfNode**. Connect the bool to Condition
   and the white True output to the clock's execution input. Prepend the If
   to the roots. Keep the clock off the root list.
4. Choose **Schedule Missing Curves Before Joint Writes**. Verify the order
   is If, curves, joint writes. More complex graphs may require extra roots.
5. Blender preview follows all execution branches once and ignores conditions.
   It cannot read live game properties. Verify actual timing and branch
   selection in the game. Export keeps the original execution semantics.

**Custom Native Node** exposes catalog types without complete templates.
Define their data slots and hex payload in Advanced. Slot names, required
payloads and effects depend on the engine build. The editor checks structure
and preserves existing managed nodes but cannot validate arbitrary payloads.

## Installation

- Blender 4.3 or newer: `Edit > Preferences > Get Extensions > ⌄ > Install from Disk...`
  and pick the `-extension-vX.Y.Z.zip`.
- Blender 3.6 – 4.1: `Edit > Preferences > Add-ons > Install...` and pick the plain
  `-vX.Y.Z.zip`.

Both zips are built with `python build_addon.py --all`.

## Credits

* [NSACloud](https://github.com/NSACloud) — reference for the overall structural
  design of the add-on
* [XenonBaruku](https://github.com/XenonBaruku) — RE JCNS 010 Editor template
