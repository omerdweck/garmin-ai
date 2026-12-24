import Toybox.Lang;
import Toybox.Math;
import Toybox.System;
import Toybox.Time;
import Toybox.WatchUi;

//! The day as the open app knows it, and the meals waiting to be sent.
module Model {
    const FRESH_SECONDS = 60;

    var busy as Boolean = false;        // a home or meal request is on its way
    var offline as Boolean = false;     // the last request never reached the server
    var refusal as String? = null;      // the server's own words, shown once
    var wanted = null;                  // what a notification button asked for, before a page could open
    var sent as Number = 0;             // attempts in this flush

    function home() as Dictionary? { return Store.homeToday(); }

    function cal() as Dictionary? {
        var h = home();
        return h == null ? null : h["cal"] as Dictionary?;
    }

    function queue() as Array<Dictionary> {
        var q = Store.get(Store.QUEUE);
        return q == null ? [] as Array<Dictionary> : q as Array<Dictionary>;
    }

    function eaten() as Number {
        var c = cal();
        var sum = c == null || c["eaten"] == null ? 0 : c["eaten"] as Number;
        return sum + Store.waitingToday();
    }

    function stale() as Boolean {
        if (queue().size() > 0) { return true; }  // meals to deliver do not wait for the minute
        var at = Store.get(Store.HOME_AT);
        return home() == null || at == null || Time.now().value() - (at as Number) > FRESH_SECONDS;
    }

    function redraw() as Void {
        var v = WatchUi.getCurrentView()[0];
        if (v instanceof Page) { v.changed(); }
    }

    //! Waiting meals first, so the numbers that come back include them.
    function refresh() as Void {
        if (busy || !Store.linked()) { return; }
        busy = true;
        sent = 0;
        if (queue().size() > 0) { sendMeal(); } else { fetchHome(); }
    }

    function fetchHome() as Void {
        Api.get("home", new Method(Model, :onHome));
    }

    function onHome(code as Number, data as Dictionary or String or Null) as Void {
        busy = false;
        if (!reached(code)) { return; }
        if (code == 200 && data instanceof Dictionary) {
            Store.saveHome(data);
            Schedule.nextMeal();
        }
        redraw();
    }

    //! Handles what every answer has in common. False: there is nothing more to do with it.
    function reached(code as Number) as Boolean {
        offline = code <= 0;
        if (code == 401) {
            busy = false;
            Store.unlink();
            swap(new PairPage());
            return false;
        }
        if (offline) {
            busy = false;
            redraw();
            return false;
        }
        return true;
    }

    // --- meals -------------------------------------------------------------

    //! Saved on the watch first: a meal is never lost to a phone that is out of range.
    function log(kcal as Number) as Void {
        var q = queue();
        q.add({
            "id" => Time.now().value().format("%d") + "-" + (Math.rand() & 0xFFFFFF).format("%06d"),
            "kcal" => kcal,
            "date" => Store.today()
        });
        Store.set(Store.QUEUE, q);
        refusal = null;
        if (!busy) {
            busy = true;
            sent = 0;
            sendMeal();
        }
    }

    function sendMeal() as Void {
        sent++;
        Api.post("food", queue()[0], new Method(Model, :onMeal));
    }

    function onMeal(code as Number, data as Dictionary or String or Null) as Void {
        if (!reached(code)) { return; }
        var q = queue();
        var done = code == 200 && data instanceof Dictionary && "done".equals(data["state"]);
        // A meal the server will never accept must not block the ones behind it.
        if (done || code == 400 || code == 422) {
            if (q.size() > 0) { q = q.slice(1, null) as Array<Dictionary>; }
            Store.set(Store.QUEUE, q);
        }
        if (done) {
            var result = (data as Dictionary)["result"] as Dictionary;
            if (result["ok"] != true) { refusal = result["text"] as String; }
            keepCal((data as Dictionary)["cal"] as Dictionary?);
            sent = 0;
        }
        // Sending the same meal again is safe: the server knows its id.
        if (q.size() > 0 && sent < 3) {
            sendMeal();
            redraw();
            return;
        }
        busy = false;
        if (!done) { offline = true; }
        else if (stale()) { refresh(); }  // the meals went out first; now the day itself
        redraw();
    }

    function keepCal(cal as Dictionary?) as Void {
        var h = Store.get(Store.HOME) as Dictionary?;
        if (cal != null && h != null) {
            h["cal"] = cal;
            Store.set(Store.HOME, h);
        }
    }

    //! The amount "undo" would remove, or null.
    function undoable() as Number? {
        var q = queue();
        if (q.size() > 0) { return busy ? null : q[q.size() - 1]["kcal"] as Number; }
        var c = cal();
        var last = c == null ? null : c["last"] as Dictionary?;
        return last == null || busy ? null : last["kcal"] as Number;
    }

    function undo() as Void {
        var q = queue();
        if (busy) { return; }
        if (q.size() > 0) {
            Store.set(Store.QUEUE, q.slice(0, q.size() - 1));
            redraw();
            return;
        }
        var c = cal();
        var last = c == null ? null : c["last"] as Dictionary?;
        if (last == null) { return; }
        busy = true;
        Api.post("undo", { "entry" => last["id"] }, new Method(Model, :onUndo));
        redraw();
    }

    function onUndo(code as Number, data as Dictionary or String or Null) as Void {
        if (!reached(code)) { return; }
        busy = false;
        if (code == 200 && data instanceof Dictionary) { keepCal(data["cal"] as Dictionary?); }
        redraw();
    }
}
