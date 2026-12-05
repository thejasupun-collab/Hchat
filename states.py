"""FSM state groups for the multi-step flows."""

from aiogram.fsm.state import State, StatesGroup


class Onboarding(StatesGroup):
    """Signup: Terms → Role → DOB → Language → Home."""
    waiting_dob = State()
    waiting_language = State()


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


class RedeemFlow(StatesGroup):
    waiting_code = State()


class RedeemCreate(StatesGroup):
    waiting_spec = State()


class CreditsFlow(StatesGroup):
    waiting_amount = State()
