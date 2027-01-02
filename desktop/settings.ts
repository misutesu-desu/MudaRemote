// Where every setting lives on the Settings page. build.mjs refuses to package a
// setting that is missing here, so a new one cannot get lost.
export type Group = { title:string; keys:string[]; hint?:string }
export type Category = { title:string; hint:string; groups:Group[] }

export const categories:Category[] = [
 {title:'Connection',hint:'Where the bot plays and which account it uses.',groups:[
  {title:'Channels',keys:['channel_id','command_channel_id']},
  {title:'Accounts',keys:['token','tokens','main_account_id']},
  {title:'Prefixes',keys:['mudae_prefix','prefix']},
 ]},
 {title:'Rolling',hint:'What it rolls, how fast, and which stored rolls it uses.',groups:[
  {title:'Rolls',keys:['rolling','roll_command','use_slash_rolls','roll_speed','skip_initial_commands']},
  {title:'Daily rolls ($rolls)',keys:['auto_rolls_enabled','auto_rolls_limit','auto_rolls_only_claim_hour','auto_rolls_in_key_mode']},
  {title:'Saved rolls ($us)',keys:['auto_us_enabled','bulk_us_enabled','us_batch_size','auto_us_limit','auto_us_stop_on_claim']},
  {title:'Kakera rolls ($mk)',keys:['auto_mk_enabled','auto_mk_full_power_only','mk_bypass_power_check']},
  {title:'Key limit',keys:['pause_on_key_limit','key_limit_pause_scope']},
  {title:'Switch from slash to text',keys:['slash_claim_limit','slash_claim_target','slash_claim_window_minutes']},
 ]},
 {title:'Claiming',hint:'Which characters are worth your claim.',groups:[
  {title:'What to claim',keys:['min_kakera','max_claim_rank','max_like_rank','claim_rounds_thresholds','auto_free_claim','reactive_snipe_on_own_rolls','reactive_snipe_delay']},
  {title:'Lists',keys:['wishlist','series_wishlist','avoid_list']},
  {title:'Before the claim reset',keys:['snipe_ignore_min_kakera_reset','enable_hybrid_panic_claim','hybrid_panic_instant_claim_min_kakera','hybrid_panic_instant_claim_max_rank','panic_roll_minutes','lurker_mode','lurker_final_round_only']},
  {title:'Claim restore ($rt)',keys:['auto_rt_enabled','rt_min_kakera','rt_ignore_min_kakera_for_wishlist','rt_only_self_rolls','rt_valuable_roll_enabled','rt_valuable_roll_min_kakera','auto_rt_after_claim','rt_in_command_channel']},
  {title:'Claim emojis',keys:['claim_emojis','randomized_claim_reactions']},
  {title:'Harem pages for the main account ($give)',keys:['auto_give_harem','harem_give_trigger','harem_give_pages','harem_give_characters','harem_give_value','harem_give_pages_text','harem_keep_first_pages','harem_check_hours','harem_give_daily_cap']},
 ]},
 {title:'Sniping',hint:'Characters other people roll.',groups:[
  {title:'Wished characters',keys:['snipe_mode','snipe_delay']},
  {title:'Series',keys:['series_snipe_mode','series_snipe_only_self_rolls','series_snipe_delay']},
  {title:'Valuable characters',keys:['kakera_snipe_mode','kakera_snipe_threshold']},
  {title:'Where and from whom',keys:['snipe_channels','character_snipe_targets','snipe_ignore_users']},
  {title:'Chat after a snipe',keys:['enable_snipe_chat_reactions','snipe_chat_messages','enable_kakera_snipe_chat_reactions','kakera_snipe_chat_messages','snipe_chat_delay_min','snipe_chat_delay_max']},
 ]},
 {title:'Kakera',hint:'Which crystals it clicks and how it spends power.',groups:[
  {title:'Your own rolls',keys:['immediate_kakera_click','reactive_kakera_delay_range','collect_purple_kakera']},
  {title:'Other people\'s rolls',keys:['kakera_reaction_snipe_mode','kakera_reaction_snipe_delay','kakera_snipe_channels','kakera_reaction_snipe_targets']},
  {title:'Only click when',hint:'With nothing turned on, every crystal counts.',keys:['kakera_filter_match_mode','only_chaos','perk_eight_only','shop_perk_7_only','mk_only','op_perk_5_only','wish_starwish_kakera_only']},
  {title:'Power and $dk',keys:['auto_dk_enabled','auto_dk_min_power','dk_power_management','dk_schedule_time','max_dk_power','kakera_power_thresholds']},
  {title:'Crystal colors',keys:['kakera_emojis','kakera_priority_order','chaos_emojis','sphere_perk_emojis','op5_kakera_emojis','mk_kakera_emojis']},
  {title:'Give kakera to the main account ($givek)',keys:['auto_give_kakera','give_kakera_threshold','give_kakera_amount_mode','give_kakera_daily_cap']},
 ]},
 {title:'Spheres',hint:'Sphere games, sphere buttons and perk 10.',groups:[
  {title:'All games',keys:['sphere_games_daily_only']},
  {title:'Harvest ($oh)',keys:['auto_oh_enabled','oh_use_individually','oh_wait_enabled','oh_wait_count','oh_priority_order','oh_unknown_explore_clicks']},
  {title:'Chest ($oc)',keys:['auto_oc_enabled','oc_wait_enabled','oc_wait_count','oc_collect_after_red','oc_reward_priority_order']},
  {title:'Quest ($oq)',keys:['auto_oq_enabled','oq_wait_enabled','oq_wait_count']},
  {title:'Trace ($ot)',keys:['auto_ot_enabled','ot_wait_enabled','ot_wait_count']},
  {title:'Sphere buttons',keys:['sphere_click_targets','sphere_collect_any_last']},
  {title:'Perk 10',keys:['auto_perk10','perk10_min_spheres','perk10_max_characters','perk10_daily_cap','perk10_amount']},
  {title:'Give spheres to the main account ($givesp)',keys:['auto_give_spheres','spheres_keep','sphere_give_interval_min']},
 ]},
 {title:'Keys and divorce',hint:'Key farming, the farming loop and automatic divorces.',groups:[
  {title:'Keys',keys:['key_mode']},
  {title:'Kakera farming loop',keys:['farm_character_enabled','farm_characters','forcedivorce_channel_id','farm_forcedivorce_before_roll','farm_forcedivorce_after_claim','farm_forcedivorce_after_other_claim']},
  {title:'Auto-divorce',keys:['auto_divorce_enabled','auto_divorce_max_kakera','auto_divorce_series','auto_divorce_protect_wishes','auto_divorce_blacklist','auto_divorce_blacklist_series']},
 ]},
 {title:'Timing',hint:'Reset times, breaks and random delays.',groups:[
  {title:'Server timers',keys:['roll_interval','claim_interval','server_reset_minute','time_rolls_to_claim_reset']},
  {title:'Schedule',keys:['scheduled_roll_times','inactive_hours']},
  {title:'Random delays',keys:['humanization_enabled','humanization_window_minutes','humanization_inactivity_seconds']},
  {title:'Status checks',keys:['hourly_tu_refresh','delay_seconds','start_delay']},
 ]},
 {title:'Kakera loot',hint:'While this is on, the preset only loots. It does not roll or snipe.',groups:[
  {title:'Operation',keys:['loot_mode','kl_amount','kl_arlp_every','scrap_target_id','scrap_amount','loot_min_cooldown','loot_max_cooldown']},
 ]},
 {title:'Startup and logs',hint:'First-run setup, extra commands and what gets logged.',groups:[
  {title:'Startup',keys:['autostart','fast_setup','fast_setup_message']},
  {title:'Extra commands',keys:['auto_p_enabled']},
  {title:'Logs',keys:['debug_mode','debug_log_categories','webhook_url','webhook_log_types']},
 ]},
]

// Counters the app keeps for its own buttons, and the single farm character that
// farm_characters replaced.
export const internal = ['fast_setup_round','perk10_now_round','farm_character']

// Edited on the Wishlist page, where long lists stay quick.
export const listPages = ['wishlist','series_wishlist','avoid_list']

// A setting that only does something while another one is on.
export const needs:Record<string,string> = {
 auto_rolls_limit:'auto_rolls_enabled', auto_rolls_only_claim_hour:'auto_rolls_enabled',
 bulk_us_enabled:'auto_us_enabled', us_batch_size:'auto_us_enabled', auto_us_limit:'auto_us_enabled', auto_us_stop_on_claim:'auto_us_enabled',
 auto_mk_full_power_only:'auto_mk_enabled', mk_bypass_power_check:'auto_mk_enabled',
 key_limit_pause_scope:'pause_on_key_limit',
 reactive_snipe_delay:'reactive_snipe_on_own_rolls',
 hybrid_panic_instant_claim_min_kakera:'enable_hybrid_panic_claim', hybrid_panic_instant_claim_max_rank:'enable_hybrid_panic_claim',
 lurker_final_round_only:'lurker_mode',
 rt_valuable_roll_min_kakera:'rt_valuable_roll_enabled',
 snipe_delay:'snipe_mode',
 series_snipe_only_self_rolls:'series_snipe_mode', series_snipe_delay:'series_snipe_mode',
 kakera_snipe_threshold:'kakera_snipe_mode',
 snipe_chat_messages:'enable_snipe_chat_reactions', kakera_snipe_chat_messages:'enable_kakera_snipe_chat_reactions',
 kakera_reaction_snipe_delay:'kakera_reaction_snipe_mode', kakera_snipe_channels:'kakera_reaction_snipe_mode', kakera_reaction_snipe_targets:'kakera_reaction_snipe_mode',
 oh_wait_count:'oh_wait_enabled', oc_wait_count:'oc_wait_enabled', oq_wait_count:'oq_wait_enabled', ot_wait_count:'ot_wait_enabled',
 farm_characters:'farm_character_enabled', forcedivorce_channel_id:'farm_character_enabled', farm_forcedivorce_before_roll:'farm_character_enabled',
 farm_forcedivorce_after_claim:'farm_character_enabled', farm_forcedivorce_after_other_claim:'farm_character_enabled',
 auto_divorce_max_kakera:'auto_divorce_enabled', auto_divorce_series:'auto_divorce_enabled', auto_divorce_protect_wishes:'auto_divorce_enabled',
 auto_divorce_blacklist:'auto_divorce_enabled', auto_divorce_blacklist_series:'auto_divorce_enabled',
 humanization_window_minutes:'humanization_enabled', humanization_inactivity_seconds:'humanization_enabled',
 give_kakera_threshold:'auto_give_kakera', give_kakera_amount_mode:'auto_give_kakera', give_kakera_daily_cap:'auto_give_kakera',
 spheres_keep:'auto_give_spheres', sphere_give_interval_min:'auto_give_spheres',
 harem_give_trigger:'auto_give_harem', harem_give_pages:'auto_give_harem', harem_give_characters:'auto_give_harem', harem_give_value:'auto_give_harem',
 harem_give_pages_text:'auto_give_harem', harem_keep_first_pages:'auto_give_harem', harem_check_hours:'auto_give_harem', harem_give_daily_cap:'auto_give_harem',
 fast_setup_message:'fast_setup',
 debug_log_categories:'debug_mode',
}

const allKeys = categories.flatMap(c => c.groups.flatMap(g => g.keys))

/** What is wrong with the lists above for these packaged settings. */
export function layoutProblems(fields:string[]):string[]{
 const known = new Set(fields), placed = new Set([...allKeys, ...internal])
 return [
  ...fields.filter(k => !placed.has(k)).map(k => k + ' has no place on the Settings page'),
  ...[...placed, ...listPages, ...Object.keys(needs), ...Object.values(needs)].filter(k => !known.has(k)).map(k => k + ' is not a setting'),
  ...allKeys.filter((k, i) => allKeys.indexOf(k) !== i).map(k => k + ' is listed twice'),
 ]
}

/** "Name (explanation)" as a short name and its explanation. */
export function splitLabel(label:string):[string,string]{
 const text = label.replace(/[:.]\s*$/, '')
 const match = /^(.+?)\s*\((.+)\)$/.exec(text)
 if(!match) return [text, '']
 // Commands and values such as "wa, ha" or "kakeraY" keep their case.
 return [match[1], match[2].replace(/^[a-z]+(?=\s)/, w => w.charAt(0).toUpperCase() + w.slice(1))]
}
