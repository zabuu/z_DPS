"""Absorb tracking and dropping fights that recorded nothing."""
from pathlib import Path
import pytest
from lupa.lua51 import LuaRuntime

ROOT = Path(__file__).resolve().parents[1]

SETUP = '''
STUB.units.player = {name="Zabbu", class="MAGE", hp=1000, max=1000}
STUB.units.party1 = {name="Bankuu", class="PRIEST", hp=600, max=1000}
STUB.units.party2 = {name="Zqdc", class="SHAMAN", hp=900, max=900}
STUB.party = 2
STUB.fire("VARIABLES_LOADED")
STUB.fire("PLAYER_ENTERING_WORLD")
function log(ev, line) STUB.fire(ev, line) end
function combat(on) STUB.units.player.combat = on; if on then STUB.fire("PLAYER_REGEN_DISABLED") else STUB.fire("PLAYER_REGEN_ENABLED") end end
function endfight() combat(false); STUB.tick(1); STUB.tick(1); STUB.tick(1); assert(not zDPS.inFight) end
function player(seg, name) local s = zDPS.Data.Segment(seg); return s and s.players[name] end
'''


@pytest.fixture
def lua():
    lua = LuaRuntime(unpack_returned_tuples=True)
    lua.execute(f'dofile("{ROOT}/tests/wow_stub.lua")')
    lua.execute(f'STUB.load("{ROOT}")')
    lua.execute(SETUP)
    return lua


def test_shield_cast_on_other_credits_the_priest(lua):
    lua.execute('''
log("CHAT_MSG_SPELL_PARTY_BUFF", "Bankuu casts Power Word: Shield on Zabbu.")
log("CHAT_MSG_SPELL_PERIODIC_SELF_BUFFS", "You gain Power Word: Shield.")
combat(true)
log("CHAT_MSG_COMBAT_CREATURE_VS_SELF_HITS", "Boar hits you for 50. (100 absorbed)")
log("CHAT_MSG_COMBAT_CREATURE_VS_SELF_HITS", "Boar hits you for 150.")
log("CHAT_MSG_COMBAT_CREATURE_VS_SELF_MISSES", "Boar attacks. You absorb all the damage.")
''')
    b = lua.eval('player("current", "Bankuu")')
    # full absorb estimated from the average Boar melee hit on Zabbu: (50 + 150) / 2 = 100
    assert b.absorb == 200
    s = b.absorbs["Power Word: Shield"]
    assert s.n == 2 and s.full == 1 and s.est == 100
    assert b.absorbTargets["Zabbu"] == 200
    assert lua.eval('player("total", "Bankuu")').absorb == 200
    assert lua.eval('player("current", "Zabbu")').absorb == 0
    rows = lua.eval('''(function() local out = {}; local seg = zDPS.Data.Segment("current")
      zDPS.Data.PlayerRows(seg, zDPS.Data.metricByKey.absorbs, out); return out end)()''')
    assert rows.n == 1 and rows[1].name == "Bankuu" and rows[1].value == 200


def test_shield_without_cast_line_guesses_only_priest(lua):
    lua.execute('''
log("CHAT_MSG_SPELL_PERIODIC_PARTY_BUFFS", "Zqdc gains Power Word: Shield.")
combat(true)
log("CHAT_MSG_COMBAT_CREATURE_VS_PARTY_HITS", "Boar hits Zqdc for 10. (90 absorbed)")
''')
    assert lua.eval('player("current", "Bankuu")').absorb == 90


def test_self_shield_and_school_matching(lua):
    lua.execute('''
log("CHAT_MSG_SPELL_PERIODIC_SELF_BUFFS", "You gain Fire Ward.")
log("CHAT_MSG_SPELL_PERIODIC_SELF_BUFFS", "You gain Ice Barrier.")
combat(true)
log("CHAT_MSG_COMBAT_CREATURE_VS_SELF_HITS", "Boar hits you for 5. (40 absorbed)")
log("CHAT_MSG_SPELL_CREATURE_VS_SELF_DAMAGE", "Imp's Firebolt hits you for 3 Fire damage. (30 absorbed)")
''')
    me = lua.eval('player("current", "Zabbu")')
    assert me.absorbs["Ice Barrier"].v == 40   # Fire Ward does not cover melee
    assert me.absorbs["Fire Ward"].v == 30     # oldest shield that covers Fire
    lua.execute('log("CHAT_MSG_SPELL_AURA_GONE_SELF", "Fire Ward fades from you.")')
    lua.execute('log("CHAT_MSG_SPELL_CREATURE_VS_SELF_DAMAGE", "Imp\'s Firebolt hits you for 3 Fire damage. (20 absorbed)")')
    me = lua.eval('player("current", "Zabbu")')
    assert me.absorbs["Ice Barrier"].v == 60 and me.absorb == 90


def test_absorb_with_no_known_shield_goes_to_unknown(lua):
    lua.execute('''
combat(true)
log("CHAT_MSG_COMBAT_CREATURE_VS_SELF_HITS", "Boar hits you for 5. (40 absorbed)")
''')
    assert lua.eval('player("current", "Unknown")').absorb == 40


def test_superwow_cast_event(lua):
    lua.execute('''
SpellInfo = function(id) if id == 10901 then return "Power Word: Shield" end end
STUB.units["0xF1"] = {name="Bankuu"}; STUB.units["0xF2"] = {name="Zqdc"}
zDPS.Data.OnCastEvent("0xF1", "0xF2", "CAST", 10901)
log("CHAT_MSG_SPELL_PERIODIC_PARTY_BUFFS", "Zqdc gains Power Word: Shield.")
combat(true)
log("CHAT_MSG_COMBAT_CREATURE_VS_PARTY_HITS", "Boar hits Zqdc for 10. (70 absorbed)")
''')
    assert lua.eval('player("current", "Bankuu")').absorbs["Power Word: Shield"].v == 70


def test_empty_fight_is_dropped(lua):
    lua.execute('''
combat(true)
log("CHAT_MSG_SPELL_SELF_DAMAGE", "Your Fireball hits Boar for 300.")
endfight()
STUB.tick(5)
log("CHAT_MSG_SPELL_PERIODIC_PARTY_BUFFS", "Bankuu gains Elixir of the Mongoose.")
combat(true)                 -- combat flag, nothing happens
STUB.tick(4)
endfight()
''')
    assert lua.eval('table.getn(zDPS.Data.history)') == 1
    # the window keeps showing the last real fight
    assert lua.eval('player("current", "Zabbu")').dmg == 300
    # total time only counts the real fight
    assert lua.eval('zDPS.Data.Segment("total").combatTime') < 4
    # the elixir waits for the next real pull
    lua.execute('''
combat(true)
log("CHAT_MSG_SPELL_SELF_DAMAGE", "Your Fireball hits Boar for 100.")
endfight()
''')
    assert lua.eval('table.getn(zDPS.Data.history)') == 2
    assert lua.eval('player("current", "Bankuu")').consumables["Elixir of the Mongoose"] == 1


def test_first_fight_empty_leaves_nothing(lua):
    lua.execute('combat(true); STUB.tick(2); endfight()')
    assert lua.eval('table.getn(zDPS.Data.history)') == 0
    assert lua.eval('zDPS.Data.Segment("current")') is None


def test_absorb_metric_detail(lua):
    lua.execute('''
log("CHAT_MSG_SPELL_PARTY_BUFF", "Bankuu casts Power Word: Shield on Zabbu.")
combat(true)
log("CHAT_MSG_COMBAT_CREATURE_VS_SELF_HITS", "Boar hits you for 50. (100 absorbed)")
''')
    out = lua.eval('''(function() local out = {}; local p = player("current", "Bankuu")
      zDPS.Data.metricByKey.absorbs.detail(p, "absorbs", "Power Word: Shield", out); return out end)()''')
    names = [out[i].name for i in range(1, out.n + 1)]
    assert names[0] == "Partial soaks" and names[-1] == "Total"


def test_absorbs_window_and_popup(lua):
    lua.execute('''
log("CHAT_MSG_SPELL_PARTY_BUFF", "Bankuu casts Power Word: Shield on Zabbu.")
combat(true)
log("CHAT_MSG_COMBAT_CREATURE_VS_SELF_HITS", "Boar hits you for 50. (100 absorbed)")
log("CHAT_MSG_COMBAT_CREATURE_VS_SELF_MISSES", "Boar attacks. You absorb all the damage.")
STUB.time = STUB.time + 10
zDPS.UI.SetMetric("absorbs")
zDPS.UI.Refresh()
''')
    assert lua.eval('zDPS.UI.Title()').startswith("Absorbs · Current")
    first = lua.eval('zDPS.UI.RowAt(1)')
    assert first.name == "Bankuu" and first.text == "150 (15)  100%"
    lua.execute('zDPS.UI.ClickRow(1, "LeftButton")')
    assert lua.eval('zDPS.Detail.frame.title:GetText()') == "Bankuu  ·  Absorbs"
    legend = lua.eval('(function() local t={} for i,r in ipairs(zDPS.Detail.LegendRows()) do if r:IsShown() then t[r.name:GetText()]=r.value:GetText() end end return t end)()')
    assert legend["Partial soaks"] == "1  100" and legend["Full soaks"] == "1  ~50" and legend["Total"] == "150  (2)"
    lua.execute('this = zDPS.Detail.frame.tabs[2]; this.scripts.OnClick()')
    assert lua.eval('zDPS.Detail.ListRows()[1].name:GetText()') == "Zabbu"
    legend = lua.eval('(function() local t={} for i,r in ipairs(zDPS.Detail.LegendRows()) do if r:IsShown() then t[r.name:GetText()]=r.value:GetText() end end return t end)()')
    assert legend["Absorbed"] == "150" and legend["Share"] == "100%"
