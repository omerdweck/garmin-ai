import Toybox.Application;
import Toybox.Lang;
import Toybox.Notifications;
import Toybox.System;
import Toybox.WatchUi;

class App extends Application.AppBase {
    function initialize() {
        AppBase.initialize();
    }

    function getInitialView() as [WatchUi.Views] or [WatchUi.Views, WatchUi.InputDelegates] {
        Theme.load();
        Schedule.wakeEvent();
        if (Toybox has :Notifications) {
            Notifications.registerForNotificationMessages(method(:onNotification));
        }
        var page = Store.linked() ? new HomePage() : new PairPage();
        return [page, new PageDelegate(page)];
    }

    (:glance)
    function getGlanceView() as [WatchUi.GlanceView] or [WatchUi.GlanceView, WatchUi.GlanceViewDelegate] or Null {
        return [new Glance()];
    }

    function getServiceDelegate() as [System.ServiceDelegate] {
        return [new Service()];
    }

    //! A button on one of our notifications opened the app.
    function onNotification(message as Notifications.NotificationMessage) as Void {
        if (message.type != Notifications.NOTIFICATION_MESSAGE_TYPE_SELECTED) { return; }
        Model.wanted = message.action != null ? message.action : message.data;
        var view = WatchUi.getCurrentView()[0];
        if (view instanceof HomePage) { view.follow(); }
    }

    //! The background service finished while the app is open.
    function onBackgroundData(data as Application.PersistableType) as Void {
        Model.redraw();
    }
}
