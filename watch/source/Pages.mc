import Toybox.Graphics;
import Toybox.Lang;
import Toybox.System;
import Toybox.Timer;
import Toybox.WatchUi;

//! Linking the watch: shows six digits to type on the website, and waits.
class PairPage extends Page {
    hidden var secret as String? = null;
    hidden var code as String? = null;
    hidden var failed as Boolean = false;
    hidden var timer as Timer.Timer = new Timer.Timer();
    hidden var asked as Number = 0;
    hidden var shown as Boolean = false;

    function initialize() { Page.initialize(); }

    function onShow() as Void {
        shown = true;
        if (secret == null) { start(); } else { wait(); }
    }

    function onHide() as Void {
        shown = false;
        timer.stop();
    }

    hidden function start() as Void {
        failed = false;
        code = null;
        asked = 0;
        Api.post("pair/start", { "name" => str(Rez.Strings.WatchName) }, method(:onStart));
        changed();
    }

    function onStart(status as Number, data as Dictionary or String or Null) as Void {
        if (status == 200 && data instanceof Dictionary) {
            secret = data["token"] as String;
            code = data["code"] as String;
            wait();
        } else {
            failed = true;
        }
        restart();
    }

    //! Every five seconds at first, slower once the member is clearly not in a hurry.
    hidden function wait() as Void {
        if (shown) { timer.start(method(:ask), asked < 24 ? 5000 : 15000, false); }
    }

    function ask() as Void {
        asked++;
        Api.post("pair/state", { "token" => secret }, method(:onState));
    }

    function onState(status as Number, data as Dictionary or String or Null) as Void {
        var state = status == 200 && data instanceof Dictionary ? data["state"] : null;
        if ("ok".equals(state)) {
            Store.set(Store.TOKEN, secret);
            swap(new HomePage());
        } else if ("expired".equals(state)) {
            secret = null;
            if (shown) { start(); }
        } else {
            wait();
        }
    }

    function build() as Array<Block> {
        if (failed) {
            return [Block.title(str(Rez.Strings.NoConnection), Theme.warn), Block.para(str(Rez.Strings.NoConnectionHelp)),
                Block.row(str(Rez.Strings.Again), null, :again)] as Array<Block>;
        }
        if (code == null) { return [Block.gap(), Block.gap(), Block.para(str(Rez.Strings.Moment))] as Array<Block>; }
        var c = code as String;
        return [Block.title(str(Rez.Strings.PairTitle), Graphics.COLOR_WHITE),
            Block.number(c.substring(0, 3) + "-" + c.substring(3, 6)),
            Block.para(str(Rez.Strings.PairHelp)), Block.note(str(Rez.Strings.PairWait))] as Array<Block>;
    }

    function act(id) as Void { start(); }
}

class HomePage extends Page {
    function initialize() { Page.initialize(); }

    function onShow() as Void {
        if (Model.stale()) { Model.refresh(); }
        changed();
        if (Model.wanted != null) { WatchUi.requestUpdate(); }
    }

    function onUpdate(dc as Dc) as Void {
        Page.onUpdate(dc);
        follow();
    }

    //! Opens what a notification button asked for.
    function follow() as Void {
        var what = Model.wanted;
        if (what == null) { return; }
        Model.wanted = null;
        if (what instanceof Number) {
            Model.log(what);
            open(new FoodPage());
        } else if ("food".equals(what)) {
            open(new FoodPage());
        } else {
            var home = Model.home();
            if ("ease".equals(what) && home != null && home["workout"] != null) {
                open(new EasePage(home["workout"] as Dictionary));
            } else {
                open(new TodayPage());
            }
        }
    }

    function build() as Array<Block> {
        var out = [] as Array<Block>;
        var home = Model.home();
        if (home == null) {
            out.add(Block.title(str(Model.offline ? Rez.Strings.NoConnection : Rez.Strings.Moment), Graphics.COLOR_WHITE));
            if (Model.offline) {
                out.add(Block.note(str(Rez.Strings.NoConnectionHelp)));
                out.add(Block.row(str(Rez.Strings.Again), null, :again));
            }
        } else {
            var alert = home["alert"] as Dictionary?;
            var verdict = home["verdict"] as Dictionary?;
            if (alert != null) {
                out.add(Block.title(alert["title"] as String, Theme.warn));
            } else if (verdict != null) {
                out.add(Block.title(verdict["title"] as String, Theme.level(verdict["level"])));
            } else {
                out.add(Block.title(home["line"] as String, Graphics.COLOR_WHITE));
            }
            if (Model.offline) { out.add(Block.note(str(Rez.Strings.OldData))); }
            var w = home["workout"] as Dictionary?;
            out.add(Block.row(str(Rez.Strings.Today), w == null ? null : w["name"] as String, :today));
        }
        var cal = Model.cal();
        if (home == null || (cal != null && cal["on"] == true)) {
            var left = cal == null ? null : (cal["target"] as Number) - Model.eaten();
            out.add(Block.row(str(Rez.Strings.LogFood), left == null ? null
                : left >= 0 ? str(Rez.Strings.GlanceLeft) + " " + thousands(left)
                : str(Rez.Strings.GlanceOver) + " " + thousands(-left), :food));
        }
        out.add(Block.row(str(Rez.Strings.AskCoach), null, :ask));
        out.add(Block.row(str(Rez.Strings.Settings), null, :settings));
        return out;
    }

    function act(id) as Void {
        if (id == :today) { open(new TodayPage()); }
        else if (id == :food) { open(new FoodPage()); }
        else if (id == :ask) { open(new AskPage()); }
        else if (id == :settings) { open(new SettingsPage()); }
        else { Model.offline = false; Model.refresh(); changed(); }
    }
}

//! The day's advice, the reasons for it, and the button that acts on it.
class TodayPage extends Page {
    function initialize() { Page.initialize(); }

    function onShow() as Void { changed(); }

    function build() as Array<Block> {
        var out = [] as Array<Block>;
        var home = Model.home();
        if (home == null) { return [Block.gap(), Block.para(str(Rez.Strings.Moment))] as Array<Block>; }
        var alert = home["alert"] as Dictionary?;
        var verdict = home["verdict"] as Dictionary?;
        var workout = home["workout"] as Dictionary?;
        var sleep = home["sleep"] as Dictionary?;
        if (alert != null) {
            out.add(Block.title(alert["title"] as String, Theme.warn));
            out.add(Block.para(alert["text"] as String));
        } else if (verdict != null) {
            out.add(Block.title(verdict["title"] as String, Theme.level(verdict["level"])));
            out.add(Block.para(verdict["advice"] as String));
        } else {
            out.add(Block.title(str(Rez.Strings.NoData), Graphics.COLOR_WHITE));
        }
        if (workout != null && workout["can_ease"] == true) { out.add(Block.row(str(Rez.Strings.Ease), null, :ease)); }
        out.add(Block.row(str(Rez.Strings.AskWhy), null, :why));
        if (alert != null) {
            var why = alert["why"] as Array<String>;
            if (why.size() > 0) { out.add(Block.gap()); out.add(Block.note(str(Rez.Strings.Reasons))); }
            for (var i = 0; i < why.size(); i++) { out.add(Block.para(why[i])); }
        }
        if (sleep != null && alert == null) {
            var min = sleep["min"] as Number?;
            var line = min == null ? "" : str(Rez.Strings.Slept) + " " + (min / 60).format("%d") + ":" + (min % 60).format("%02d");
            if (sleep["score"] != null) {
                line += (line.length() > 0 ? ", " : "") + str(Rez.Strings.Score) + " " + (sleep["score"] as Number).format("%d");
            }
            out.add(Block.gap());
            out.add(Block.note(line));
        }
        if (workout != null) {
            out.add(Block.note((workout["name"] as String) + ", " + (workout["min"] as Number).format("%d") + " " + str(Rez.Strings.Minutes)));
        }
        return out;
    }

    function act(id) as Void {
        var home = Model.home() as Dictionary;
        if (id == :ease) { open(new EasePage(home["workout"] as Dictionary)); }
        else { open(new AnswerPage(str(Rez.Strings.WhyQuestion))); }
    }
}

//! Asks before changing the plan, then says what happened.
class EasePage extends Page {
    hidden var workout as Dictionary;
    hidden var state as Symbol = :ask;
    hidden var result as String = "";

    function initialize(w as Dictionary) {
        Page.initialize();
        workout = w;
    }

    function build() as Array<Block> {
        if (state == :wait) { return [Block.gap(), Block.gap(), Block.para(str(Rez.Strings.Updating))] as Array<Block>; }
        if (state == :done) {
            return [Block.gap(), Block.para(result), Block.row(str(Rez.Strings.Close), null, :close)] as Array<Block>;
        }
        return [Block.title(str(Rez.Strings.EaseQuestion), Graphics.COLOR_WHITE),
            Block.para((workout["name"] as String) + " " + str(Rez.Strings.EaseExplain)),
            Block.pair(str(Rez.Strings.Yes), :yes, str(Rez.Strings.No), :close)] as Array<Block>;
    }

    function act(id) as Void {
        if (id == :close) {
            WatchUi.popView(WatchUi.SLIDE_IMMEDIATE);
            return;
        }
        state = :wait;
        Api.post("ease", { "workout" => workout["id"] }, method(:onAnswer));
        restart();
    }

    function onAnswer(code as Number, data as Dictionary or String or Null) as Void {
        if (!Model.reached(code) && code == 401) { return; }
        if (code == 200 && data instanceof Dictionary) {
            if ("pending".equals(data["state"])) {
                Api.get("job/" + data["job"], method(:onAnswer));
                return;
            }
            result = (data["result"] as Dictionary)["text"] as String;
            Store.set(Store.HOME_AT, null);  // the plan changed: the home page asks again
        } else {
            result = str(code <= 0 ? Rez.Strings.NoConnectionHelp : Rez.Strings.Trouble);
        }
        state = :done;
        restart();
    }
}

class FoodPage extends Page {
    function initialize() { Page.initialize(); }

    function onShow() as Void { changed(); }

    //! How much of the day's target was eaten, around the edge of the glass.
    function overlay(dc as Dc) as Void {
        var cal = Model.cal();
        if (cal == null || cal["target"] == null) { return; }
        var part = Model.eaten().toFloat() / (cal["target"] as Number);
        var over = part > 1;
        if (over) { part = 1.0; }
        var pen = w / 36;
        dc.setPenWidth(pen);
        if (Theme.round) {
            dc.setColor(Theme.surface, Graphics.COLOR_TRANSPARENT);
            dc.drawCircle(w / 2, h / 2, w / 2 - pen / 2 - 1);
            var deg = (part * 360).toNumber();
            if (deg > 0) {
                dc.setColor(over ? Theme.warn : Theme.accent, Graphics.COLOR_TRANSPARENT);
                dc.drawArc(w / 2, h / 2, w / 2 - pen / 2 - 1, Graphics.ARC_CLOCKWISE, 90, 90 - (deg >= 360 ? 359 : deg));
            }
        } else {
            dc.setColor(Theme.surface, Graphics.COLOR_TRANSPARENT);
            dc.fillRectangle(0, 0, w, pen);
            dc.setColor(over ? Theme.warn : Theme.accent, Graphics.COLOR_TRANSPARENT);
            dc.fillRectangle(w - (w * part).toNumber(), 0, w, pen);
        }
        dc.setPenWidth(1);
    }

    function build() as Array<Block> {
        var out = [] as Array<Block>;
        var cal = Model.cal();
        if (cal != null && cal["on"] != true) {
            return [Block.gap(), Block.para(str(Rez.Strings.TrackingOff))] as Array<Block>;
        }
        if (cal != null) {
            var target = cal["target"] as Number;
            var left = target - Model.eaten();
            out.add(Block.number(thousands(left < 0 ? -left : left)));
            // Takes the place of a line, never adds one: the buttons must not move under a finger.
            var waiting = Model.queue().size() > 0 && !Model.busy;
            out.add(Block.note(waiting ? str(Rez.Strings.Waiting)
                : str(left < 0 ? Rez.Strings.OverOf : Rez.Strings.LeftOf) + " " + thousands(target)));
        } else {
            out.add(Block.title(str(Rez.Strings.LogFood), Graphics.COLOR_WHITE));
        }
        if (Model.refusal != null) { out.add(Block.note(Model.refusal as String)); }
        out.add(Block.pair("200", 200, "400", 400));
        out.add(Block.pair("600", 600, "800", 800));
        if (Voice.available()) { out.add(Block.row(str(Rez.Strings.SayFood), null, :voice)); }
        out.add(Block.row(str(Rez.Strings.OtherAmount), null, :other));
        var last = Model.undoable();
        if (last != null) { out.add(Block.row(str(Rez.Strings.Undo), last.format("%d"), :undo)); }
        return out;
    }

    function act(id) as Void {
        if (id instanceof Number) {
            Model.log(id);
            buzz();
            changed();
        } else if (id == :other) {
            NumberView.push(500);
        } else if (id == :voice) {
            VoicePage.push("food");
        } else {
            Model.undo();
            changed();
        }
    }
}

class AskPage extends Page {
    static var typed as String? = null;  // from the system keyboard, which closes itself first

    function initialize() { Page.initialize(); }

    function onShow() as Void {
        var question = typed;
        if (question != null) {
            typed = null;
            open(new AnswerPage(question));
        }
    }

    function build() as Array<Block> {
        var out = [Block.title(str(Rez.Strings.AskCoach), Graphics.COLOR_WHITE)] as Array<Block>;
        if (Voice.available()) { out.add(Block.row(str(Rez.Strings.Record), null, :voice)); }
        out.add(Block.row(str(Rez.Strings.Q1), null, Rez.Strings.Q1));
        out.add(Block.row(str(Rez.Strings.Q2), null, Rez.Strings.Q2));
        out.add(Block.row(str(Rez.Strings.Q3), null, Rez.Strings.Q3));
        out.add(Block.row(str(Rez.Strings.Q4), null, Rez.Strings.Q4));
        if (WatchUi has :TextPicker) { out.add(Block.row(str(Rez.Strings.Type), null, :type)); }
        return out;
    }

    function act(id) as Void {
        if (id == :voice) { VoicePage.push("ask"); }
        else if (id == :type) { WatchUi.pushView(new WatchUi.TextPicker(""), new TypedQuestion(), WatchUi.SLIDE_IMMEDIATE); }
        else { open(new AnswerPage(str(id as ResourceId))); }
    }
}

class TypedQuestion extends WatchUi.TextPickerDelegate {
    function initialize() { TextPickerDelegate.initialize(); }

    function onTextEntered(text as String, changed as Boolean) as Boolean {
        if (text.length() > 0) { AskPage.typed = text; }
        return true;
    }
}

//! A question, the wait, and the answer.
class AnswerPage extends Page {
    hidden var question as String;
    hidden var answer as String? = null;
    hidden var failed as Boolean = false;
    hidden var started as Number;

    function initialize(q as String) {
        Page.initialize();
        question = q;
        started = System.getTimer();
        send();
    }

    hidden function send() as Void {
        failed = false;
        answer = null;
        started = System.getTimer();
        Api.post("ask", { "text" => question }, method(:onAnswer));
    }

    function onAnswer(code as Number, data as Dictionary or String or Null) as Void {
        if (!Model.reached(code) && code == 401) { return; }
        if (code == 200 && data instanceof Dictionary) {
            // The server holds each of these for a few seconds, so this is no tight loop.
            if ("pending".equals(data["state"]) && System.getTimer() - started < 180000) {
                Api.get("job/" + data["job"], method(:onAnswer));
                return;
            }
            var r = data["result"] as Dictionary?;
            if (r != null && r["text"] != null) {
                answer = r["text"] as String;
                buzz();
                restart();
                return;
            }
        }
        failed = true;
        answer = str(code <= 0 ? Rez.Strings.NoConnectionHelp : code == 429 ? Rez.Strings.TooMany : Rez.Strings.Trouble);
        restart();
    }

    function build() as Array<Block> {
        var out = [Block.note(question)] as Array<Block>;
        out.add(Block.para(answer == null ? str(Rez.Strings.Thinking) : answer as String));
        if (failed) { out.add(Block.row(str(Rez.Strings.Again), null, :again)); }
        else if (answer != null) { out.add(Block.row(str(Rez.Strings.Close), null, :close)); }
        return out;
    }

    function act(id) as Void {
        if (id == :close) { WatchUi.popView(WatchUi.SLIDE_IMMEDIATE); }
        else { send(); restart(); }
    }
}

class SettingsPage extends Page {
    function initialize() { Page.initialize(); }

    hidden function onOff(on as Boolean) as String { return str(on ? Rez.Strings.On : Rez.Strings.Off); }

    function build() as Array<Block> {
        return [Block.title(str(Rez.Strings.Settings), Graphics.COLOR_WHITE),
            Block.row(str(Rez.Strings.SetAlerts), onOff(Store.flag(Store.ALERTS_ON, true)), Store.ALERTS_ON),
            Block.row(str(Rez.Strings.SetFood), onOff(Store.flag(Store.FOOD_ON, false)), Store.FOOD_ON),
            Block.note(str(Rez.Strings.SetFoodHelp)),
            Block.note(str(Rez.Strings.UnlinkHelp))] as Array<Block>;
    }

    function act(id) as Void {
        Store.set(id as String, !Store.flag(id as String, Store.ALERTS_ON.equals(id)));
        Schedule.nextMeal();
        changed();
    }
}

function buzz() as Void {
    if (Toybox.Attention has :vibrate) { Toybox.Attention.vibrate([new Toybox.Attention.VibeProfile(50, 80)]); }
}
