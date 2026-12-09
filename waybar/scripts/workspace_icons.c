#include <gio/gdesktopappinfo.h>
#include <gtk/gtk.h>
#include <json-glib/json-glib.h>

#include <string.h>

enum { WORKSPACE_ICON_SIZE = 16 };

typedef struct {
    gint64 history;
    gchar *app_id;
    gchar *profile_icon;
    gint64 pid;
    gchar *initial_workspace;
} WorkspaceApp;

typedef struct {
    gboolean request_pending;
    GHashTable *window_workspaces;
} WorkspaceIcons;

static void workspace_app_free(gpointer data) {
    WorkspaceApp *app = data;
    g_free(app->app_id);
    g_free(app->profile_icon);
    g_free(app->initial_workspace);
    g_free(app);
}

static gchar *workspace_class(GtkWidget *button) {
    GList *classes = gtk_style_context_list_classes(gtk_widget_get_style_context(button));
    gchar *workspace = NULL;
    for (GList *item = classes; item != NULL; item = item->next) {
        const gchar *name = item->data;
        if (g_str_has_prefix(name, "ws-") && g_ascii_isdigit(name[3])) {
            workspace = g_strdup(name + 3);
            break;
        }
    }
    g_list_free(classes);
    return workspace;
}

static gchar *resolve_profile_icon(gint64 pid, const gchar *app_id,
                                   const gchar *workspace) {
    const gchar *helper = g_getenv("WAYBAR_BRAVE_PROFILE_ICON_HELPER");
    if (helper == NULL || *helper == '\0' || pid <= 0) {
        return NULL;
    }
    gchar *pid_text = g_strdup_printf("%" G_GINT64_FORMAT, pid);
    gchar *stdout_text = NULL;
    GError *error = NULL;
    gchar *icon_path = NULL;
    if (g_spawn_sync(NULL, (gchar *[]){ "python3", (gchar *)helper, pid_text,
                                      (gchar *)app_id, (gchar *)workspace, NULL },
                     NULL, G_SPAWN_SEARCH_PATH | G_SPAWN_STDERR_TO_DEV_NULL, NULL, NULL,
                     &stdout_text, NULL, NULL, &error)) {
        g_strstrip(stdout_text);
        if (*stdout_text != '\0' && g_path_is_absolute(stdout_text) &&
            g_file_test(stdout_text, G_FILE_TEST_IS_REGULAR)) {
            icon_path = g_strdup(stdout_text);
        }
    }
    g_clear_error(&error);
    g_free(stdout_text);
    g_free(pid_text);
    return icon_path;
}

static GHashTable *select_workspace_apps(JsonNode *root, WorkspaceIcons *state) {
    GHashTable *workspace_apps = g_hash_table_new_full(g_str_hash, g_str_equal,
                                                       g_free, workspace_app_free);
    if (!JSON_NODE_HOLDS_ARRAY(root)) {
        return workspace_apps;
    }

    GHashTable *current = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, g_free);
    JsonArray *clients = json_node_get_array(root);
    for (guint i = 0; i < json_array_get_length(clients); i++) {
        JsonObject *client = json_array_get_object_element(clients, i);
        JsonObject *workspace = json_object_get_object_member(client, "workspace");
        if (workspace == NULL) {
            continue;
        }
        const gchar *workspace_name = json_object_has_member(workspace, "name")
                                          ? json_object_get_string_member(workspace, "name")
                                          : NULL;
        const gchar *app_id = json_object_has_member(client, "class")
                                  ? json_object_get_string_member(client, "class")
                                  : NULL;
        if (app_id == NULL || *app_id == '\0') {
            app_id = json_object_get_string_member_with_default(client, "initialClass", "");
        }
        gint64 pid = json_object_get_int_member_with_default(client, "pid", 0);
        if (workspace_name == NULL) {
            continue;
        }
        gboolean mapped = !json_object_has_member(client, "mapped") ||
                          json_object_get_boolean_member(client, "mapped");
        gboolean hidden = json_object_has_member(client, "hidden") &&
                          json_object_get_boolean_member(client, "hidden");
        if (!mapped || hidden) {
            continue;
        }
        const gchar *address = json_object_get_string_member_with_default(client, "address", "");
        const gchar *initial_workspace = workspace_name;
        if (*address != '\0') {
            gchar *key = g_strdup_printf("%" G_GINT64_FORMAT ":%s", pid, address);
            if (state->window_workspaces != NULL) {
                const gchar *previous = g_hash_table_lookup(state->window_workspaces, key);
                if (previous != NULL) {
                    initial_workspace = previous;
                }
            }
            g_hash_table_insert(current, key, g_strdup(initial_workspace));
        }

        gint64 history = json_object_has_member(client, "focusHistoryID")
                             ? json_object_get_int_member(client, "focusHistoryID")
                             : -1;
        if (history < 0) {
            history = G_MAXINT64;
        }
        WorkspaceApp *old_app = g_hash_table_lookup(workspace_apps, workspace_name);
        if (old_app == NULL || history < old_app->history) {
            WorkspaceApp *new_app = g_new0(WorkspaceApp, 1);
            new_app->history = history;
            new_app->app_id = g_strdup(app_id);
            new_app->pid = pid;
            new_app->initial_workspace = g_strdup(initial_workspace);
            g_hash_table_replace(workspace_apps, g_strdup(workspace_name), new_app);
        }
    }
    g_clear_pointer(&state->window_workspaces, g_hash_table_unref);
    state->window_workspaces = current;
    return workspace_apps;
}

static GdkPixbuf *load_icon(GtkWidget *label, const gchar *app_id,
                            const gchar *profile_icon, gint scale) {
    if (profile_icon != NULL) {
        GError *error = NULL;
        GdkPixbuf *pixbuf = gdk_pixbuf_new_from_file_at_scale(
            profile_icon, WORKSPACE_ICON_SIZE * scale, WORKSPACE_ICON_SIZE * scale,
            TRUE, &error);
        g_clear_error(&error);
        if (pixbuf != NULL) {
            return pixbuf;
        }
    }
    GtkIconTheme *theme = gtk_icon_theme_get_for_screen(gtk_widget_get_screen(label));
    if (theme == NULL) {
        return NULL;
    }

    GList *apps = g_app_info_get_all();
    GIcon *chosen = NULL;
    gchar *lower_id = g_ascii_strdown(app_id, -1);
    for (GList *item = apps; item != NULL && chosen == NULL; item = item->next) {
        GAppInfo *app = item->data;
        const gchar *id = g_app_info_get_id(app);
        if (id != NULL) {
            gchar *base_id = g_ascii_strdown(id, -1);
            if (g_str_has_suffix(base_id, ".desktop")) {
                base_id[strlen(base_id) - strlen(".desktop")] = '\0';
            }
            if (g_strcmp0(base_id, lower_id) == 0) {
                GIcon *icon = g_app_info_get_icon(app);
                if (icon != NULL) {
                    chosen = g_object_ref(icon);
                }
            }
            g_free(base_id);
        }
        if (chosen == NULL && G_IS_DESKTOP_APP_INFO(app)) {
            const gchar *wm_class = g_desktop_app_info_get_startup_wm_class(
                G_DESKTOP_APP_INFO(app));
            if (wm_class != NULL && g_ascii_strcasecmp(wm_class, app_id) == 0) {
                GIcon *icon = g_app_info_get_icon(app);
                if (icon != NULL) {
                    chosen = g_object_ref(icon);
                }
            }
        }
    }
    g_list_free_full(apps, g_object_unref);

    GdkPixbuf *pixbuf = NULL;
    if (chosen != NULL) {
        GtkIconInfo *info = gtk_icon_theme_lookup_by_gicon_for_scale(
            theme, chosen, WORKSPACE_ICON_SIZE, scale, GTK_ICON_LOOKUP_FORCE_SIZE);
        if (info != NULL) {
            pixbuf = gtk_icon_info_load_icon(info, NULL);
            g_object_unref(info);
        }
        g_object_unref(chosen);
    }
    if (pixbuf == NULL && *app_id != '\0') {
        pixbuf = gtk_icon_theme_load_icon_for_scale(
            theme, app_id, WORKSPACE_ICON_SIZE, scale, GTK_ICON_LOOKUP_FORCE_SIZE, NULL);
    }
    if (pixbuf == NULL && g_strcmp0(app_id, lower_id) != 0) {
        pixbuf = gtk_icon_theme_load_icon_for_scale(
            theme, lower_id, WORKSPACE_ICON_SIZE, scale, GTK_ICON_LOOKUP_FORCE_SIZE, NULL);
    }
    if (pixbuf == NULL) {
        pixbuf = gtk_icon_theme_load_icon_for_scale(
            theme, "application-x-executable", WORKSPACE_ICON_SIZE, scale,
            GTK_ICON_LOOKUP_FORCE_SIZE, NULL);
    }
    g_free(lower_id);
    return pixbuf;
}

static gboolean draw_workspace_icon(GtkWidget *widget, cairo_t *cr, gpointer data) {
    (void)data;
    GdkPixbuf *icon = g_object_get_data(G_OBJECT(widget), "workspace-icon-pixbuf");
    gint scale = gtk_widget_get_scale_factor(widget);
    if (icon == NULL ||
        scale != GPOINTER_TO_INT(g_object_get_data(G_OBJECT(widget), "workspace-icon-scale"))) {
        return FALSE;
    }
    GtkAllocation allocation;
    gtk_widget_get_allocation(widget, &allocation);
    gint width = gdk_pixbuf_get_width(icon);
    gint height = gdk_pixbuf_get_height(icon);
    // Center the icon on whole buffer pixels before converting to logical coordinates.
    gint x = (allocation.width * scale - width) / 2;
    gint y = (allocation.height * scale - height) / 2;
    cairo_save(cr);
    cairo_scale(cr, 1.0 / scale, 1.0 / scale);
    gdk_cairo_set_source_pixbuf(cr, icon, x, y);
    cairo_paint(cr);
    cairo_restore(cr);
    return TRUE;
}

static void set_label_icon(GtkWidget *label, const gchar *app_id,
                           const gchar *profile_icon) {
    if (!g_object_get_data(G_OBJECT(label), "workspace-icon-draw-connected")) {
        g_signal_connect(label, "draw", G_CALLBACK(draw_workspace_icon), NULL);
        g_object_set_data(G_OBJECT(label), "workspace-icon-draw-connected",
                          GINT_TO_POINTER(TRUE));
    }
    const gchar *old_app_id = g_object_get_data(G_OBJECT(label), "workspace-app-id");
    const gchar *old_profile_icon = g_object_get_data(G_OBJECT(label), "workspace-profile-icon");
    gint scale = gtk_widget_get_scale_factor(label);
    gint old_scale = GPOINTER_TO_INT(g_object_get_data(G_OBJECT(label), "workspace-icon-scale"));
    if (g_strcmp0(old_app_id, app_id) == 0 &&
        g_strcmp0(old_profile_icon, profile_icon) == 0 &&
        (app_id == NULL || scale == old_scale)) {
        return;
    }
    g_object_set_data_full(G_OBJECT(label), "workspace-app-id",
                           g_strdup(app_id), g_free);
    g_object_set_data_full(G_OBJECT(label), "workspace-profile-icon",
                           g_strdup(profile_icon), g_free);
    g_object_set_data(G_OBJECT(label), "workspace-icon-scale", GINT_TO_POINTER(scale));
    GdkPixbuf *icon = app_id != NULL ? load_icon(label, app_id, profile_icon, scale) : NULL;
    g_object_set_data_full(G_OBJECT(label), "workspace-icon-pixbuf", icon,
                           icon != NULL ? g_object_unref : NULL);
    gint size = icon != NULL ? WORKSPACE_ICON_SIZE : -1;
    gtk_widget_set_size_request(label, size, size);
    gtk_widget_queue_draw(label);
}

static void update_workspace_labels(GtkWidget *widget, GHashTable *workspace_apps,
                                    gboolean inside_workspaces) {
    inside_workspaces = inside_workspaces ||
                        g_strcmp0(gtk_widget_get_name(widget), "workspaces") == 0;
    if (inside_workspaces && GTK_IS_LABEL(widget)) {
        GtkWidget *button = gtk_widget_get_parent(widget);
        while (button != NULL && !GTK_IS_BUTTON(button)) {
            button = gtk_widget_get_parent(button);
        }
        if (button != NULL) {
            gchar *workspace_name = workspace_class(button);
            const gchar *number = gtk_label_get_text(GTK_LABEL(widget));
            if (workspace_name != NULL && number != NULL &&
                g_str_equal(workspace_name, number)) {
                WorkspaceApp *app = g_hash_table_lookup(workspace_apps, workspace_name);
                set_label_icon(widget, app != NULL ? app->app_id : NULL,
                               app != NULL ? app->profile_icon : NULL);
            }
            g_free(workspace_name);
        }
    }
    if (!GTK_IS_CONTAINER(widget)) {
        return;
    }
    GList *children = gtk_container_get_children(GTK_CONTAINER(widget));
    for (GList *item = children; item != NULL; item = item->next) {
        update_workspace_labels(GTK_WIDGET(item->data), workspace_apps, inside_workspaces);
    }
    g_list_free(children);
}

typedef struct {
    WorkspaceIcons *state;
    gchar *json;
} WorkspaceRequest;

static void workspace_request_free(gpointer data) {
    WorkspaceRequest *request = data;
    g_free(request->json);
    g_free(request);
}

static void resolve_workspace_apps(GTask *task, gpointer source, gpointer data,
                                   GCancellable *cancellable) {
    WorkspaceRequest *request = data;
    (void)source;
    (void)cancellable;
    JsonParser *parser = json_parser_new();
    GHashTable *apps = NULL;
    if (json_parser_load_from_data(parser, request->json, -1, NULL)) {
        apps = select_workspace_apps(json_parser_get_root(parser), request->state);
        GHashTableIter iter;
        gpointer value;
        g_hash_table_iter_init(&iter, apps);
        while (g_hash_table_iter_next(&iter, NULL, &value)) {
            WorkspaceApp *app = value;
            if (g_ascii_strcasecmp(app->app_id, "brave-browser") == 0 ||
                g_ascii_strcasecmp(app->app_id, "brave") == 0 ||
                g_ascii_strcasecmp(app->app_id, "com.brave.Browser") == 0) {
                app->profile_icon = resolve_profile_icon(app->pid, app->app_id, app->initial_workspace);
            }
        }
    }
    g_object_unref(parser);
    g_task_return_pointer(task, apps, apps != NULL ? (GDestroyNotify)g_hash_table_unref : NULL);
}

static void on_workspace_apps_resolved(GObject *source, GAsyncResult *result, gpointer data) {
    (void)source;
    WorkspaceIcons *state = data;
    GHashTable *apps = g_task_propagate_pointer(G_TASK(result), NULL);
    if (apps != NULL) {
        GList *windows = gtk_window_list_toplevels();
        for (GList *item = windows; item != NULL; item = item->next) {
            update_workspace_labels(GTK_WIDGET(item->data), apps, FALSE);
        }
        g_list_free(windows);
        g_hash_table_unref(apps);
    }
    state->request_pending = FALSE;
}

static void on_clients_received(GObject *source, GAsyncResult *result, gpointer data) {
    WorkspaceIcons *state = data;
    gchar *stdout_text = NULL;
    if (g_subprocess_communicate_utf8_finish(G_SUBPROCESS(source), result,
                                            &stdout_text, NULL, NULL)) {
        GTask *task = g_task_new(NULL, NULL, on_workspace_apps_resolved, state);
        WorkspaceRequest *request = g_new(WorkspaceRequest, 1);
        request->state = state;
        request->json = stdout_text;
        g_task_set_task_data(task, request, workspace_request_free);
        g_task_run_in_thread(task, resolve_workspace_apps);
        g_object_unref(task);
    } else {
        g_free(stdout_text);
        state->request_pending = FALSE;
    }
    g_object_unref(source);
}

static gboolean refresh_workspace_icons(gpointer data) {
    WorkspaceIcons *state = data;
    if (state->request_pending) {
        return G_SOURCE_CONTINUE;
    }
    GError *error = NULL;
    GSubprocess *process = g_subprocess_new(
        G_SUBPROCESS_FLAGS_STDOUT_PIPE | G_SUBPROCESS_FLAGS_STDERR_SILENCE,
        &error, "hyprctl", "-j", "clients", NULL);
    if (process == NULL) {
        g_clear_error(&error);
        return G_SOURCE_CONTINUE;
    }
    state->request_pending = TRUE;
    g_subprocess_communicate_utf8_async(process, NULL, NULL,
                                        on_clients_received, state);
    return G_SOURCE_CONTINUE;
}

G_MODULE_EXPORT void gtk_module_init(gint *argc, gchar ***argv) {
    (void)argc;
    (void)argv;
    if (g_strcmp0(g_get_prgname(), "waybar") != 0) {
        return;
    }
    static WorkspaceIcons state;
    g_timeout_add_seconds(1, refresh_workspace_icons, &state);
}
