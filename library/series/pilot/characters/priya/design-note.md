# Priya Raman - Pass 1 blockout design note

Written for the verification packet to record verifiable design rationale.

## Keypose mechanics
EMPTY_shoulderL at (-0.225, 0, 1.43), matrix_parent_inverse set to its inverse, sh.rotation_euler.x = -2.0; see the take-4 note.

## Wrapper finding
The wrapper binds 'scene' before agent code and open_mainfile invalidated it; take-4's keypose script rebinds that name and the operator fixed the wrapper to re-ref.

## Palette decisions
Saturated warm palette decided plus the cross-palette contrast question for the operator gate.

## Render constraints
The headless wrapper constrains render quality: denoise is off. blender_render does not return the script's printed output, so verification relies on error-free responses (asserts raise on failure) plus local_file read-backs.

## OBJ export and axis convention (take 6 repair)
The OBJ is re-exported from priya-blockout.blend WITHOUT SM_Floor, so the mesh is character-only; the turnaround and keypose renders keep the floor. The OBJ is Y-up (Blender obj_export convention: vertical span 1.758 m on Y, horizontal spans 0.55 m on X and 0.4235 m on Z). Dara's OBJ is Z-up, so each packet documents its own convention. The front, three-quarter and side views are regenerated deterministically from priya-raman.obj by verify_blockout.py (Y-up projection), replacing the take-5 top views that assumed Z-up.