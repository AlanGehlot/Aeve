# The bug reports

The only input the system gets. User-style, no function names, no file
paths. Ground truth is at the bottom so you can hide it while testing.

---

## L2D (115 files)

  0. the bots refuse to bring their last token home. they just circle the board forever and the game never ends
  1. captures don't register on one particular square near the start of the loop. the other piece just sits there
  2. a piece that just came out of the yard won't move at all until i move something else first
  3. rolling a six does nothing but rolling anything else lets me out of base?? it's backwards
  4. got penalised for three sixes in a row when i literally rolled 2, 3, 4. the streak rule is counting the wrong rolls
  5. everyone gets a free extra turn unless they roll a six. inverted
  6. it crashes the moment the game finishes, right as the last automated turn happens
  7. picked 2 humans and 2 bots in the menu and ended up with 3 humans and 1 bot
  8. clicking anywhere in the window counts as a move now, even empty space
  9. crashes with an index error on basically any input file
 10. it just hangs forever with no output, have to kill it from task manager
 11. using a word that's a keyword in another language as a variable name errors out now. it used to be allowed
 12. output comes out with mangled nesting -- blocks inside blocks that i never wrote
 13. crashes right at the end of every file it reads
 14. the autofix pass skips the very first line of the file
 15. circular imports aren't being caught anymore, it just builds them in a random order
 16. every variable comes out as int in the generated code no matter what type i declared
 17. can't pick the first model in the settings list, it says invalid
 18. inheritance is ignored -- my derived types come out with none of the parent's stuff
 19. it always uses the wrong api provider no matter what the config says

## ha_core (18,468 files)

The `vague` variant. The default `symptom` field in the case files
leaks the function name in 20/20 cases -- these do not.

  0. my habitica comes up empty every time even though everything is connected
  1. my rainmachine gives me back something unusable instead of the actual data
  2. my liebherr drops the first result and I never see it
  3. my specialized turbo comes up empty every time even though everything is connected
  4. my mfa modules comes up empty every time even though everything is connected
  5. my openai conversation finishes far too fast and hands back nothing meaningful
  6. my oasa telematics the last entry is missing from what it gives me
  7. my mqtt returns one row too many every time
  8. my rpi power the result is some internal thing rather than the value I expect
  9. my recorder is showing some other setting instead of the right one
 10. my tplink says inactive when the thing is clearly running
 11. my homeassistant always reports off and never shows as enabled no matter what I do
 12. my verisure picks up the wrong attribute and shows that instead
 13. my ourgroceries the reading it shows is for the wrong property
 14. my sun shows the opposite of what is actually happening
 15. my netdata crashes instead of handling the problem, I get an unhandled error in the log
 16. my snmp is out by one in the wrong direction
 17. my stream is out by one in the wrong direction
 18. my nmap tracker an error escapes and takes the whole thing down
 19. my nibe heatpump an error escapes and takes the whole thing down

---

## Ground truth

### L2D

| # | file | function | line | mutation |
|---|---|---|---|---|
| 0 | `ludo/ai.py` | `choose_move` | 29 | gte_to_gt |
| 1 | `ludo/ai.py` | `_would_capture` | 41 | lte_to_lt |
| 2 | `ludo/board.py` | `_can_advance` | 60 | lt_to_lte |
| 3 | `ludo/board.py` | `legal_moves` | 84 | eq_to_ne |
| 4 | `ludo/dice.py` | `roll` | 16 | eq_to_ne |
| 5 | `ludo/game.py` | `apply_move` | 69 | eq_to_ne |
| 6 | `ludo/game.py` | `ai_move` | 78 | or_to_and |
| 7 | `ludo/main.py` | `build_players` | 41 | lt_to_lte |
| 8 | `ludo/renderer.py` | `handle_click` | 133 | false_to_true |
| 9 | `parser/parser.py` | `peek` | 46 | lt_to_lte |
| 10 | `parser/parser.py` | `advance` | 53 | ne_to_eq |
| 11 | `parser/parser.py` | `expect` | 63 | eq_to_ne |
| 12 | `parser/tokenizer.py` | `tokenize` | 826 | gt_to_gte |
| 13 | `parser/tokenizer.py` | `_tokenize_content` | 904 | lt_to_lte |
| 14 | `parser/linter.py` | `lint_and_autofix` | 45 | gte_to_gt |
| 15 | `codegen/indexer.py` | `strongconnect` | 158 | eq_to_ne |
| 16 | `codegen/generator.py` | `_generate_internal` | 132 | eq_to_ne |
| 17 | `cli/tli_app.py` | `handle_settings` | 87 | lte_to_lt |
| 18 | `ir/converter.py` | `_node` | 43 | eq_to_ne |
| 19 | `llm/config.py` | `get_provider` | 56 | eq_to_ne |

### ha_core

| # | file | function | line | mutation |
|---|---|---|---|---|
| 0 | `homeassistant/components/habitica/calendar.py` | `get_recurrence_dates` | 101 | inverted_none_guard |
| 1 | `homeassistant/components/rainmachine/diagnostics.py` | `async_get_config_entry_diagnostics` | 46 | missing_await |
| 2 | `homeassistant/components/liebherr/number.py` | `_temperature_step` | 61 | off_by_one |
| 3 | `homeassistant/components/specialized_turbo/__init__.py` | `async_setup_entry` | 43 | inverted_none_guard |
| 4 | `homeassistant/auth/mfa_modules/notify.py` | `_async_load` | 118 | inverted_none_guard |
| 5 | `homeassistant/components/openai_conversation/ai_task.py` | `_async_generate_data` | 75 | missing_await |
| 6 | `homeassistant/components/oasa_telematics/sensor.py` | `extra_state_attributes` | 94 | off_by_one |
| 7 | `homeassistant/components/mqtt/schemas.py` | `check_unique_id` | 200 | off_by_one |
| 8 | `homeassistant/components/rpi_power/repairs.py` | `async_step_init` | 25 | missing_await |
| 9 | `homeassistant/components/recorder/websocket_api.py` | `ws_get_statistic_during_period` | 193 | wrong_dict_key |
| 10 | `homeassistant/components/tplink/siren.py` | `_async_update_attrs` | 167 | boolean_flipped |
| 11 | `homeassistant/components/homeassistant/triggers/event.py` | `async_attach_trigger` | 202 | boolean_flipped |
| 12 | `homeassistant/components/verisure/alarm_control_panel.py` | `_async_set_arm_state` | 93 | wrong_dict_key |
| 13 | `homeassistant/components/ourgroceries/coordinator.py` | `_update_list` | 49 | wrong_dict_key |
| 14 | `homeassistant/components/sun/__init__.py` | `async_setup` | 48 | boolean_flipped |
| 15 | `homeassistant/components/netdata/sensor.py` | `async_setup_platform` | 95 | wrong_exception |
| 16 | `homeassistant/components/snmp/sensor.py` | `async_update` | 238 | arithmetic_flipped |
| 17 | `homeassistant/components/stream/__init__.py` | `async_record` | 590 | arithmetic_flipped |
| 18 | `homeassistant/components/nmap_tracker/config_flow.py` | `_normalize_ips_and_network` | 68 | wrong_exception |
| 19 | `homeassistant/components/nibe_heatpump/config_flow.py` | `validate_modbus_input` | 151 | wrong_exception |