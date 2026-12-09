#include <gtk/gtk.h>

typedef struct {
    gboolean pointer_inside;
    gboolean opened;
    guint timeout_id;
} HoverState;

static void hover_state_free(gpointer data) {
    HoverState *state = data;
    if (state->timeout_id != 0) {
        g_source_remove(state->timeout_id);
    }
    g_free(state);
}

static gboolean launch_calendar(gpointer data) {
    GtkWidget *event_box = GTK_WIDGET(data);
    HoverState *state = g_object_get_data(G_OBJECT(event_box), "clock-hover-state");
    if (state == NULL) {
        return G_SOURCE_REMOVE;
    }
    state->timeout_id = 0;
    if (!gtk_widget_get_mapped(event_box) || !state->pointer_inside || state->opened) {
        return G_SOURCE_REMOVE;
    }

    const gchar *applet = g_getenv("WAYBAR_CLOCK_HOVER_APPLET");
    if (applet == NULL || *applet == '\0') {
        return G_SOURCE_REMOVE;
    }
    gchar *argv[] = {"/usr/bin/python3", (gchar *)applet, "calendar", NULL};
    if (g_spawn_async(NULL, argv, NULL, G_SPAWN_SEARCH_PATH,
                      NULL, NULL, NULL, NULL)) {
        state->opened = TRUE;
    }
    return G_SOURCE_REMOVE;
}

static gboolean on_enter(GtkWidget *widget, GdkEventCrossing *event, gpointer data) {
    (void)data;
    if (event->detail == GDK_NOTIFY_INFERIOR) {
        return FALSE;
    }
    HoverState *state = g_object_get_data(G_OBJECT(widget), "clock-hover-state");
    if (state == NULL) {
        return FALSE;
    }
    state->pointer_inside = TRUE;
    if (!state->opened && state->timeout_id == 0) {
        state->timeout_id = g_timeout_add_full(
            G_PRIORITY_DEFAULT, 450, launch_calendar, g_object_ref(widget),
            g_object_unref);
    }
    return FALSE;
}

static gboolean on_leave(GtkWidget *widget, GdkEventCrossing *event, gpointer data) {
    (void)data;
    if (event->detail == GDK_NOTIFY_INFERIOR) {
        return FALSE;
    }
    HoverState *state = g_object_get_data(G_OBJECT(widget), "clock-hover-state");
    if (state == NULL) {
        return FALSE;
    }
    state->pointer_inside = FALSE;
    if (state->timeout_id != 0) {
        g_source_remove(state->timeout_id);
        state->timeout_id = 0;
    }
    state->opened = FALSE;
    return FALSE;
}

static void attach_to_clock(GtkWidget *label) {
    if (!GTK_IS_LABEL(label) || g_strcmp0(gtk_widget_get_name(label), "clock") != 0) {
        return;
    }
    GtkWidget *event_box = gtk_widget_get_parent(label);
    if (!GTK_IS_EVENT_BOX(event_box) ||
        g_object_get_data(G_OBJECT(event_box), "clock-hover-state") != NULL) {
        return;
    }

    HoverState *state = g_new0(HoverState, 1);
    g_object_set_data_full(G_OBJECT(event_box), "clock-hover-state", state,
                           hover_state_free);
    gtk_widget_add_events(event_box, GDK_ENTER_NOTIFY_MASK | GDK_LEAVE_NOTIFY_MASK);
    g_signal_connect(event_box, "enter-notify-event", G_CALLBACK(on_enter), NULL);
    g_signal_connect(event_box, "leave-notify-event", G_CALLBACK(on_leave), NULL);
}

static gboolean on_widget_map(GSignalInvocationHint *hint, guint n_values,
                              const GValue *values, gpointer data) {
    (void)hint;
    (void)data;
    if (n_values > 0 && GTK_IS_WIDGET(g_value_get_object(&values[0]))) {
        attach_to_clock(GTK_WIDGET(g_value_get_object(&values[0])));
    }
    return TRUE;
}

G_MODULE_EXPORT void gtk_module_init(gint *argc, gchar ***argv) {
    (void)argc;
    (void)argv;
    if (g_strcmp0(g_get_prgname(), "waybar") != 0) {
        return;
    }
    gpointer widget_class = g_type_class_ref(GTK_TYPE_WIDGET);
    guint signal_id = g_signal_lookup("map", GTK_TYPE_WIDGET);
    if (signal_id != 0) {
        g_signal_add_emission_hook(signal_id, 0, on_widget_map, NULL, NULL);
    }
    g_type_class_unref(widget_class);
}
