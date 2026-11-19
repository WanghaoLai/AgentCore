"""Only consume native tool lifecycle, never inspect arguments/results/errors."""

from nanobot.agent.hook import AgentHook


class ToolObservationHook(AgentHook):
    def __init__(self, trace):
        super().__init__()
        self.trace = trace

    async def before_execute_tool(self, context, tool_call, tool, params):
        self.trace.tool_start(tool_call.id)

    async def after_execute_tool(self, context, tool_call, tool, params, result):
        self.trace.tool_end(tool_call.id)

    async def on_execute_tool_error(self, context, tool_call, tool, params, error):
        self.trace.tool_end(tool_call.id, "failed")
