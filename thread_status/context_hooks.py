"""Read-only native task context binding. No get_session_env/env fallback authority."""
from contextvars import ContextVar, copy_context
from copy import deepcopy
from dataclasses import dataclass


@dataclass(frozen=True)
class ForkBinding:
    agent_ref: object
    session: str
    turn: str
    task: str
    key: str
    history: list


FORK_BINDING = ContextVar('thread_status_fork_binding', default=None)


def task_route(home, session_id, turn_id, task_id='', history=None, *, capture=True):
    from hermes_constants import get_hermes_home
    from gateway.session_context import session_context_engaged
    from agent.delegation_context import is_delegated_child_context
    from hermes_cli.profiles import get_active_profile_name
    from agent.subagent_lifecycle import get_active_subagent_parent
    from agent.notification_presentation import event_presentation_muted
    if (not session_id or not turn_id or not session_context_engaged()
            or is_delegated_child_context() or get_hermes_home().resolve() != home.resolve()):
        return None
    context = copy_context()
    # Enumerating bound variables distinguishes never-bound from process env fallback.
    values = {k.name: v for k, v in context.items() if k.name.startswith('HERMES_SESSION_')}
    names = ('PLATFORM', 'CHAT_ID', 'CHAT_TYPE', 'THREAD_ID', 'SCOPE_ID', 'SESSION_KEY',
             'ID', 'MESSAGE_ID', 'PROFILE', 'PARENT_CHAT_ID', 'USER_ID')
    data = {name: values.get('HERMES_SESSION_' + name) for name in names}
    # SESSION_KEY is named HERMES_SESSION_KEY, not HERMES_SESSION_SESSION_KEY.
    data['SESSION_KEY'] = values.get('HERMES_SESSION_KEY')
    if (any(type(value) is not str for value in data.values())
            or (data['ID'] and data['ID'] != session_id) or not data['SESSION_KEY']):
        return None
    if data['PLATFORM'] == 'telegram':
        from .telegram_scope import context_route
        if not context_route(data):
            return None
    elif (data['PLATFORM'] != 'discord' or data['CHAT_TYPE'] != 'thread' or not data['SCOPE_ID']
          or not data['THREAD_ID'] or data['CHAT_ID'] != data['THREAD_ID']):
        return None
    agent = get_active_subagent_parent()
    # Empty raw ID is normal on reuse; only the actual context-bound agent can
    # corroborate it. Never consult env, a global agent or a matching body.
    if (agent is None or getattr(agent, 'session_id', None) != session_id
            or getattr(agent, '_current_turn_id', None) != turn_id
            or not getattr(agent, '_current_task_id', None)
            or (task_id and getattr(agent, '_current_task_id', None) != task_id)
            or getattr(agent, '_gateway_session_key', None) != data['SESSION_KEY']
            or getattr(agent, '_persist_disabled', False)
            or getattr(agent, '_parent_session_id', None)
            or getattr(agent, '_mute_notification_reply', False)
            or event_presentation_muted('message.complete', session_id)):
        return None
    active = get_active_profile_name()
    if data['PROFILE'] and data['PROFILE'] != active:
        return None
    from weakref import ref
    data['AGENT_REF'] = ref(agent)
    if capture:
        binding = ForkBinding(data['AGENT_REF'], session_id, turn_id, agent._current_task_id,
                              data['SESSION_KEY'], deepcopy(history if history is not None else
                                                           getattr(agent, '_session_messages', [])))
        context.run(FORK_BINDING.set, binding)
    return data, context


def bound_fork_parent(home, session):
    """Revalidate the exact weak-bound host agent, not a runtime label or DB lookup."""
    binding = FORK_BINDING.get()
    if binding is None or binding.session != session:
        return None
    parent = binding.agent_ref()
    if parent is None or getattr(parent, '_gateway_session_key', None) != binding.key:
        return None
    route = task_route(home, session, binding.turn, binding.task, capture=False)
    if not route or route[0]['AGENT_REF']() is not parent:
        return None
    return parent, binding.history


class ContextHooks:
    def beginning(self, *, session_id='', turn_id='', task_id='', parent_session_id='', **kwargs):
        if parent_session_id:
            return None
        route = task_route(self.home, session_id, turn_id, task_id)
        if route and route[0]['PLATFORM'] == getattr(self, 'platform', 'discord'):
            self.post(self._bind_context, route, session_id, turn_id)
        else:
            self.diagnostics['native_context_rejected'] += 1
        return None

    def _bind_context(self, route, session_id, turn_id):
        from dataclasses import replace
        data, context = route
        thread = data['THREAD_ID']
        scope = self.scopes.get(thread)
        if scope is None and (self.operations.enroll_parents or getattr(self, 'platform', 'discord') == 'telegram'):
            self._queue_context(route, self._bind_context, (session_id, turn_id))
            return
        if (scope and self.sessions.get(data['SESSION_KEY']) == thread
                and (thread, data['MESSAGE_ID']) not in self.admissions):
            # Identity GET may still be in flight; retain one latest source-bound
            # prologue, never a body-matched or near-time association.
            self.pending_bindings[thread] = (route, session_id, turn_id)
            return
        if (scope is None or data['SCOPE_ID'] != scope.guild
                or (data['PARENT_CHAT_ID'] and data['PARENT_CHAT_ID'] != scope.parent)
                or self.sessions.get(data['SESSION_KEY']) != thread
                or self.admissions.get((thread, data['MESSAGE_ID'])) != self.consumer.generations[thread]
                or thread in self.consumer.stopped):
            self.diagnostics['native_scope_rejected'] += 1
            return
        claim = (thread, data['MESSAGE_ID'])
        if self.admission_turns.get(claim, turn_id) != turn_id:
            self.diagnostics['reused_admission_turn_rejected'] += 1
            return
        self.admission_turns[claim] = turn_id
        while len(self.admission_turns) > 1024:
            self.admission_turns.popitem(last=False)
        self.turns[(session_id, turn_id)] = (thread, self.consumer.generations[thread])
        previous = self.bound_agents.get(thread)
        if previous and previous() is not None and previous() is data['AGENT_REF']():
            self.diagnostics['native_reused_agent_turn'] += 1
        self.bound_agents[thread] = data['AGENT_REF']
        self.session_ids[session_id] = thread
        while len(self.session_ids) > 256:
            self.session_ids.popitem(last=False)
        while len(self.turns) > 256:
            self.turns.popitem(last=False)
        self.diagnostics['native_turn_bound'] += 1
        if not data['ID']:
            self.diagnostics['native_empty_raw_id_bound'] += 1
        opener = self.openers.pop(thread, None)
        if opener and opener.id == data['MESSAGE_ID'] and opener.generation == self.consumer.generations[thread]:
            self.consumer.submit(replace(opener, session_id=session_id, turn_id=turn_id,
                                         context=context, defer_semantic=False))

    def _native_output(self, session_id, turn_id, kind, identity, body, phase, task_id='', history=None):
        route = task_route(self.home, session_id, turn_id, task_id, history)
        if (not route or route[0]['PLATFORM'] != getattr(self, 'platform', 'discord')
                or not identity or not isinstance(body, str) or not body.strip()):
            self.diagnostics['native_output_unbound'] += 1
            return
        self.post(self._context_output, route, session_id, turn_id, kind, identity, body[:8000], phase,
                  len(body) > 8000)

    def _context_output(self, route, session_id, turn_id, kind, identity, body, phase, truncated):
        from .engine import Event
        data, context = route
        thread = data['THREAD_ID']
        scope = self.scopes.get(thread)
        if scope is None and (self.operations.enroll_parents or getattr(self, 'platform', 'discord') == 'telegram'):
            args = (session_id, turn_id, kind, identity, body, phase, truncated)
            self._queue_context(route, self._context_output, args)
            return
        binding = self.turns.get((session_id, turn_id))
        # Compression rotates the durable session ID in the SAME native turn. Only
        # transfer an existing binding for that exact turn/key/scope and generation.
        if binding is None:
            matches = [(sid, b) for (sid, turn), b in self.turns.items() if turn == turn_id and b[0] == thread]
            if self.session_db:
                for sid, previous in matches:
                    row = self.session_db.get_session(sid)
                    if row and row.get('end_reason') == 'compression' and self.session_db.get_compression_tip(sid) == session_id:
                        binding = previous
                        self.turns.pop((sid, turn_id), None)
                        self.turns[(session_id, turn_id)] = binding
                        self.diagnostics['native_compression_rebound'] += 1
                        break
        if self.session_db:
            row = self.session_db.get_session(session_id)
            if row and row.get('ended_at') is not None:
                self.diagnostics['ended_session_output_rejected'] += 1
                return
        if (scope is None or data['SCOPE_ID'] != scope.guild
                or (data['PARENT_CHAT_ID'] and data['PARENT_CHAT_ID'] != scope.parent)
                or self.sessions.get(data['SESSION_KEY']) != thread
                or self.admissions.get((thread, data['MESSAGE_ID'])) != self.consumer.generations.get(thread)
                or self.admission_turns.get((thread, data['MESSAGE_ID'])) != turn_id
                or binding is None or binding[0] != thread):
            self.diagnostics['native_output_unbound'] += 1
            return
        accepted = self.consumer.submit(Event(thread, kind, identity, binding[1], body, phase=phase,
                                  session_id=session_id, turn_id=turn_id, context=context, truncated=truncated))
        if accepted:
            self.diagnostics['native_' + kind] += 1

    def tool(self, *, session_id='', turn_id='', task_id='', tool_call_id='', result='', **kwargs):
        self._native_output(session_id, turn_id, 'tool_message', tool_call_id, result, 'stage', task_id)

    def assistant(self, *, session_id='', turn_id='', task_id='', assistant_response='', conversation_history=None, **kwargs):
        # A complete visible final can classify status, but is NEVER a send receipt.
        self.diagnostics['assistant_delivery_unproven'] += 1
        self._native_output(session_id, turn_id, 'assistant_message', 'final:' + turn_id,
                            assistant_response, 'final', task_id, conversation_history)

    def interim(self, *, session_id='', turn_id='', task_id='', iteration=None, text='', **kwargs):
        if type(iteration) is not int or iteration < 0:
            self.diagnostics['interim_identity_unproven'] += 1
            return
        self._native_output(session_id, turn_id, 'assistant_message', f'stage:{iteration}', text, 'stage', task_id)
