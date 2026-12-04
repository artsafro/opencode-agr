"""Set the dedicated port before add-on startup timers run."""
import bpy

bpy.context.scene.blendermcp_port = 19884
bpy.context.scene.name = "AGR isolated review"
bpy.context.scene.blendermcp_auto_start_server = True
if bpy.context.active_object:
    bpy.context.active_object.name = "AGR_Review_Cube"
