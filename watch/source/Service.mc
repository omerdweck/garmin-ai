import Toybox.Application;
import Toybox.Background;
import Toybox.Lang;
import Toybox.Notifications;
import Toybox.System;

//! Runs without the app being open: the morning check and the meal reminder.
(:background)
class Service extends System.ServiceDelegate {
    //! About an hour of asking, then the app itself is the way to look.
    const MAX_TRIES = 6;

    function initialize() {
        ServiceDelegate.initialize();
    }

    function onWakeTime() as Void {
        Store.set(Store.TRIES, 0);
        morning();
    }

    function onTemporalEvent() as Void {
        var what = Store.get(Store.NEXT);
        Store.set(Store.NEXT, null);
        if (Schedule.MORNING.equals(what)) {
            morning();
        } else if (Schedule.FOOD.equals(what)) {
            remindToLog();
            Schedule.nextMeal();
            Background.exit(null);
        } else {
            Background.exit(null);
        }
    }

    function morning() as Void {
        if (!Store.linked() || !Store.flag(Store.ALERTS_ON, true) || Store.today().equals(Store.get(Store.ALERTED))) {
            Schedule.nextMeal();
            Background.exit(null);
            return;
        }
        Api.post("morning", {}, method(:onMorning));
    }

    function onMorning(code as Number, data as Dictionary or String or Null) as Void {
        if (code == 401) {
            Store.unlink();
            Background.exit(null);
            return;
        }
        if (code != 200 || !(data instanceof Dictionary) || data["wait"] == true) {
            var tries = Store.get(Store.TRIES);
            tries = tries == null ? 1 : (tries as Number) + 1;
            Store.set(Store.TRIES, tries);
            if (tries < MAX_TRIES) {
                Schedule.retryMorning();
            } else {
                Schedule.nextMeal();
            }
            Background.exit(null);
            return;
        }
        var home = data["home"] as Dictionary;
        Store.saveHome(home);
        var alert = home["alert"] as Dictionary?;
        if (alert != null) {
            Store.set(Store.ALERTED, Store.today());
            show(alert);
        }
        Schedule.nextMeal();
        Background.exit("home");
    }

    function show(alert as Dictionary) as Void {
        var title = alert["title"] as String;
        if (Toybox has :Notifications) {
            var actions = [] as Array;
            if (alert["ease"] == true) {
                actions.add({ :label => text(Rez.Strings.Ease), :data => "ease" });
            }
            actions.add({ :label => text(Rez.Strings.Why), :data => "why" });
            Notifications.showNotification(title, "", {
                :body => alert["text"] as String,
                :data => "alert",
                :actions => actions as Array<Notifications.Action>,
                :dismissPrevious => true
            });
        } else {
            Background.requestApplicationWake(title);
        }
    }

    function remindToLog() as Void {
        if (!(Toybox has :Notifications)) { return; }
        Notifications.showNotification(text(Rez.Strings.FoodReminder), "", {
            :data => "food",
            :actions => [
                { :label => "400", :data => 400 },
                { :label => "600", :data => 600 },
                { :label => text(Rez.Strings.OtherAmount), :data => "food" }
            ] as Array<Notifications.Action>,
            :dismissPrevious => true
        });
    }

    function text(id as ResourceId) as String {
        return Application.loadResource(id) as String;
    }
}
