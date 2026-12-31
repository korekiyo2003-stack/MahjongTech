"""Offline navigation, synthetic frames only."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_continuation_vision as fixtures


class Progress(unittest.TestCase):
    setUp = fixtures.Cycle.setUp
    frame = fixtures.Cycle.frame
    replay = fixtures.Cycle.replay

    def test_lobby_no_progress_across_retries(self):
        c = self.ctrl
        c._vision_capture_and_analyze.return_value = self.frame("lobby", ranked_entry=(932, 195))
        c._pick_target_click_args.return_value = (932,195,{})
        c._auto_next_click.return_value = True
        for trigger in ("manual_lobby", "infinite_retry"):
            self.assertEqual(self.run_cycle(c,trigger), "no_progress")
        c._auto_next_click.assert_called_once()

    def test_submenu_unknown_no_double_back(self):
        f = self.frame("wrong_submenu", back_btn=(105,46))
        u = self.frame("unknown", back_btn=(105,46))
        self.assertEqual(self.replay(u,f,f,u,f), [(105,46,"recovery_submenu_back_btn")])

    def test_gift_rematch_confirm(self):
        gift = self.frame("dialog", dialog_confirm=(640,450))
        gift[0].details["dialog_text"] = "获得奖励"
        again = self.frame("settlement", settlement_again=(745,620))
        confirm = self.frame("dialog", dialog_confirm=(640,450))
        confirm[0].details["dialog_text"] = "再来一场"
        c = self.ctrl
        c._vision_capture_and_analyze.side_effect = [gift,gift,gift,again,again,confirm,confirm]
        c._pick_target_click_args.return_value = (640,450,{})
        c._match_req_seq = 0
        c._wait_for_queue_confirmation.side_effect = [False,True]
        c._wait_for_match_start_or_exit.side_effect = lambda text: setattr(c,"_auto_next_match_started",True)
        self.assertEqual(self.run_cycle(c,"manual"),"matched")
        clicks = [x.args for x in c._auto_next_click.call_args_list]
        self.assertEqual([x[2] for x in clicks], ["dialog_confirm","settlement_again","dialog_confirm"])


    def test_confirmation_waits_for_timer_after_modal(self):
        from backend.monitor import MonitorController
        for with_reward in (False, True):
            with self.subTest(with_reward=with_reward):
                self.setUp()
                c = self.ctrl
                gift = self.frame("dialog", dialog_confirm=(640,562))
                gift[0].details["dialog_text"] = "获得奖励"
                again = self.frame("settlement", settlement_again=(955,660))
                again[0].targets["settlement_again"].cv_method = "dual_settlement_labels"
                confirm = self.frame("dialog", dialog_confirm=(528,528))
                confirm[0].details["dialog_text"] = "再来一场"
                c._vision_capture_and_analyze.side_effect = (
                    ([gift,gift] if with_reward else []) + [again,again,confirm,confirm,confirm,
                    fixtures.Cycle.ticker(self, 1),fixtures.Cycle.ticker(self, 2)])
                c._match_req_seq = 0
                c._auto_next_click.return_value = True
                c._pick_target_click_args.side_effect = lambda a,k,*_: (
                    a.targets[k].x_1280,a.targets[k].y_720,{})
                c._wait_for_queue_confirmation.side_effect = MonitorController._wait_for_queue_confirmation.__get__(c)
                c._wait_for_match_start_or_exit.side_effect = lambda text: setattr(c,"_auto_next_match_started",True)
                self.assertEqual(self.run_cycle(c,"manual"),"matched")
                self.assertEqual(c._auto_next_state["queue_confirmed_by"],"bottom_left_timer_tick")
                self.assertEqual([x.args[:2] for x in c._auto_next_click.call_args_list],
                                 ([(640,562)] if with_reward else [])+[(955,660),(528,528)])
                c._log_auto_next_error.assert_not_called()


    def test_reward_can_need_second_dismissal(self):
        gift = self.frame("dialog", dialog_confirm=(640,562))
        gift[0].details["dialog_text"] = "获得奖励"
        gift[0].targets["dialog_confirm"].cv_method = "reward_overlay"
        self.assertEqual(self.replay(*([gift]*8)), [(640,562,"dialog_confirm")]*2)

    def test_stuck_rematch_has_one_verified_retry(self):
        modal = self.frame("dialog", dialog_confirm=(528,528))
        modal[0].details["dialog_text"] = "再来一场"
        modal[0].targets["dialog_confirm"].cv_method = "rematch_pair"
        c = self.ctrl
        c._match_req_seq = 0
        c._vision_capture_and_analyze.return_value = modal
        c._pick_target_click_args.return_value = (528,528,{})
        c._wait_for_queue_confirmation.return_value = False
        c._auto_next_click.return_value = True
        for trigger in ("manual","infinite_retry"):
            self.assertEqual(self.run_cycle(c,trigger), "no_progress")
        self.assertEqual([x.args for x in c._auto_next_click.call_args_list], [(528,528,"dialog_confirm")]*2)

if __name__ == "__main__":
    unittest.main()
