"""FSM state groups for the multi-step flows."""

from aiogram.fsm.state import State, StatesGroup


class AgeGate(StatesGroup):
    waiting_dob = State()


class AdultFlow(StatesGroup):
    waiting_language = State()


class Broadcast(StatesGroup):
    waiting_message = State()
    waiting_confirm = State()


class SettingEdit(StatesGroup):
    waiting_value = State()


class BanFlow(StatesGroup):
    waiting_target = State()


class UnbanFlow(StatesGroup):
    waiting_target = State()


class LookupFlow(StatesGroup):
    waiting_target = State()


class DirectMessage(StatesGroup):
    waiting_text = State()
