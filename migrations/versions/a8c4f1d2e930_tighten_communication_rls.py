"""tighten stage 8 communication rls policies and thread status guard

Revision ID: a8c4f1d2e930
Revises: f4c8a2d19b30
Create Date: 2026-12-27 18:35:00.000000

"""
from alembic import op

# revision identifiers, used by Alembic.
revision = "a8c4f1d2e930"
down_revision = "f4c8a2d19b30"
branch_labels = None
depends_on = None

COMPANY_UUID = "NULLIF(current_setting('app.company_id', true), '')::uuid"
STAFF_USER_UUID = "NULLIF(current_setting('app.staff_user_id', true), '')::uuid"
VISITOR_UUID = "NULLIF(current_setting('app.visitor_id', true), '')::uuid"
PLATFORM_MANAGER_UUID = "NULLIF(current_setting('app.platform_manager_id', true), '')::uuid"
PLATFORM_OFF = "current_setting('app.is_platform', true) IS DISTINCT FROM 'on'"

ACTIVE_VISITOR_CHECK = (
    "EXISTS (SELECT 1 FROM visitors v "
    f"WHERE v.id = {VISITOR_UUID} AND v.status = 'active')"
)
ACTIVE_PLATFORM_CHECK = (
    "current_setting('app.is_platform', true) = 'on' "
    f"AND {PLATFORM_MANAGER_UUID} IS NOT NULL "
    "AND EXISTS (SELECT 1 FROM platform_managers pm "
    f"WHERE pm.id = {PLATFORM_MANAGER_UUID} AND pm.status = 'active')"
)


def _staff_thread_match(table_alias: str = "communication_threads", *, match_creator: bool = False) -> str:
    creator_clause = (
        f"AND su.role = {table_alias}.created_by_role " if match_creator else ""
    )
    return (
        f"({table_alias}.company_id = {COMPANY_UUID} "
        f"AND {PLATFORM_OFF} "
        f"AND {STAFF_USER_UUID} IS NOT NULL "
        "AND EXISTS (SELECT 1 FROM staff_users su "
        f"WHERE su.id = {STAFF_USER_UUID} "
        f"AND su.company_id = {table_alias}.company_id "
        "AND su.status = 'active' "
        f"{creator_clause}"
        "AND ("
        f"(su.role = 'receptionist' AND {table_alias}.channel_type IN ('visitor_reception', 'reception_admin')) "
        "OR "
        f"(su.role = 'company_admin' AND {table_alias}.channel_type IN ('reception_admin', 'company_platform'))"
        ")))"
    )


def upgrade():
    # Ensure RLS remains enabled and forced on both communication tables
    op.execute("ALTER TABLE communication_threads ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE communication_threads FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE communication_messages ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE communication_messages FORCE ROW LEVEL SECURITY")

    # Drop previous overly broad communication policies
    op.execute("DROP POLICY IF EXISTS communication_messages_insert ON communication_messages")
    op.execute("DROP POLICY IF EXISTS communication_messages_select ON communication_messages")
    op.execute("DROP POLICY IF EXISTS communication_threads_update ON communication_threads")
    op.execute("DROP POLICY IF EXISTS communication_threads_insert ON communication_threads")
    op.execute("DROP POLICY IF EXISTS communication_threads_select ON communication_threads")

    # 1. Trigger preventing immutable thread identity tampering and visitor status changes
    op.execute(
        """
        CREATE FUNCTION protect_communication_threads_update() RETURNS trigger AS $$
        DECLARE
            v_is_platform boolean := COALESCE(current_setting('app.is_platform', true), '') = 'on';
            v_company_id uuid := NULLIF(current_setting('app.company_id', true), '')::uuid;
            v_staff_id uuid := NULLIF(current_setting('app.staff_user_id', true), '')::uuid;
            v_pm_id uuid := NULLIF(current_setting('app.platform_manager_id', true), '')::uuid;
            v_allowed boolean := false;
        BEGIN
            IF NEW.company_id IS DISTINCT FROM OLD.company_id
               OR NEW.channel_type IS DISTINCT FROM OLD.channel_type
               OR NEW.visitor_id IS DISTINCT FROM OLD.visitor_id
               OR NEW.created_by_role IS DISTINCT FROM OLD.created_by_role THEN
                RAISE EXCEPTION 'Communication thread ownership and channel are immutable'
                    USING ERRCODE = '42501';
            END IF;

            IF NEW.status IS DISTINCT FROM OLD.status THEN
                IF OLD.channel_type = 'visitor_reception' THEN
                    SELECT EXISTS (
                        SELECT 1 FROM staff_users su
                        WHERE NOT v_is_platform
                          AND v_company_id = OLD.company_id
                          AND v_staff_id IS NOT NULL
                          AND su.id = v_staff_id
                          AND su.company_id = OLD.company_id
                          AND su.role = 'receptionist'
                          AND su.status = 'active'
                    ) INTO v_allowed;
                ELSIF OLD.channel_type = 'reception_admin' THEN
                    SELECT EXISTS (
                        SELECT 1 FROM staff_users su
                        WHERE NOT v_is_platform
                          AND v_company_id = OLD.company_id
                          AND v_staff_id IS NOT NULL
                          AND su.id = v_staff_id
                          AND su.company_id = OLD.company_id
                          AND su.role IN ('receptionist', 'company_admin')
                          AND su.status = 'active'
                    ) INTO v_allowed;
                ELSIF OLD.channel_type = 'company_platform' THEN
                    SELECT (
                        EXISTS (
                            SELECT 1 FROM staff_users su
                            WHERE NOT v_is_platform
                              AND v_company_id = OLD.company_id
                              AND v_staff_id IS NOT NULL
                              AND su.id = v_staff_id
                              AND su.company_id = OLD.company_id
                              AND su.role = 'company_admin'
                              AND su.status = 'active'
                        )
                        OR (
                            v_is_platform
                            AND v_pm_id IS NOT NULL
                            AND EXISTS (
                                SELECT 1 FROM platform_managers pm
                                WHERE pm.id = v_pm_id
                                  AND pm.status = 'active'
                            )
                        )
                    ) INTO v_allowed;
                END IF;

                IF NOT v_allowed THEN
                    RAISE EXCEPTION 'Visitors and unauthorised actors cannot change communication thread status'
                        USING ERRCODE = '42501';
                END IF;
            END IF;

            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE TRIGGER communication_threads_protect_update "
        "BEFORE UPDATE ON communication_threads "
        "FOR EACH ROW EXECUTE FUNCTION protect_communication_threads_update()"
    )

    # 2. Tighten communication_threads RLS (non-recursive: references only staff_users, visitors, platform_managers)
    staff_read = _staff_thread_match("communication_threads", match_creator=False)
    staff_insert = _staff_thread_match("communication_threads", match_creator=True)

    visitor_read = (
        "(communication_threads.channel_type = 'visitor_reception' "
        f"AND {VISITOR_UUID} IS NOT NULL "
        f"AND communication_threads.visitor_id = {VISITOR_UUID} "
        f"AND {ACTIVE_VISITOR_CHECK})"
    )
    visitor_insert = (
        "(communication_threads.channel_type = 'visitor_reception' "
        f"AND {VISITOR_UUID} IS NOT NULL "
        f"AND communication_threads.visitor_id = {VISITOR_UUID} "
        "AND communication_threads.created_by_role = 'visitor' "
        "AND communication_threads.status = 'waiting' "
        f"AND {ACTIVE_VISITOR_CHECK})"
    )
    visitor_update_check = (
        "(communication_threads.channel_type = 'visitor_reception' "
        f"AND {VISITOR_UUID} IS NOT NULL "
        f"AND communication_threads.visitor_id = {VISITOR_UUID} "
        "AND communication_threads.created_by_role = 'visitor' "
        "AND communication_threads.status IN ('waiting', 'open') "
        f"AND {ACTIVE_VISITOR_CHECK})"
    )

    platform_read = f"(communication_threads.channel_type = 'company_platform' AND {ACTIVE_PLATFORM_CHECK})"
    platform_insert = (
        "(communication_threads.channel_type = 'company_platform' "
        "AND communication_threads.visitor_id IS NULL "
        "AND communication_threads.created_by_role = 'platform_manager' "
        f"AND {ACTIVE_PLATFORM_CHECK})"
    )

    op.execute(
        "CREATE POLICY communication_threads_select ON communication_threads FOR SELECT "
        f"USING ({staff_read} OR {visitor_read} OR {platform_read})"
    )
    op.execute(
        "CREATE POLICY communication_threads_insert ON communication_threads FOR INSERT "
        f"WITH CHECK ({staff_insert} OR {visitor_insert} OR {platform_insert})"
    )
    op.execute(
        "CREATE POLICY communication_threads_update ON communication_threads FOR UPDATE "
        f"USING ({staff_read} OR {visitor_read} OR {platform_read}) "
        f"WITH CHECK ({staff_read} OR {visitor_update_check} OR {platform_read})"
    )

    # 3. Tighten communication_messages RLS (strict parent thread + role/channel + sender identity match)
    staff_msg_select = _staff_thread_match("t", match_creator=False)
    visitor_msg_select = (
        "(t.channel_type = 'visitor_reception' "
        f"AND {VISITOR_UUID} IS NOT NULL "
        f"AND t.visitor_id = {VISITOR_UUID} "
        f"AND {ACTIVE_VISITOR_CHECK})"
    )
    platform_msg_select = f"(t.channel_type = 'company_platform' AND {ACTIVE_PLATFORM_CHECK})"

    op.execute(
        "CREATE POLICY communication_messages_select ON communication_messages FOR SELECT "
        "USING (EXISTS (SELECT 1 FROM communication_threads t "
        "WHERE t.company_id = communication_messages.company_id "
        "AND t.id = communication_messages.thread_id "
        f"AND ({staff_msg_select} OR {visitor_msg_select} OR {platform_msg_select})))"
    )

    staff_msg_insert = (
        f"(communication_messages.company_id = {COMPANY_UUID} "
        f"AND {PLATFORM_OFF} "
        f"AND {STAFF_USER_UUID} IS NOT NULL "
        "AND communication_messages.sender_role IN ('receptionist', 'company_admin') "
        f"AND communication_messages.sender_staff_user_id = {STAFF_USER_UUID} "
        "AND communication_messages.sender_visitor_id IS NULL "
        "AND communication_messages.sender_platform_manager_id IS NULL "
        "AND EXISTS (SELECT 1 FROM staff_users su "
        "JOIN communication_threads t ON t.company_id = su.company_id "
        f"WHERE su.id = {STAFF_USER_UUID} "
        "AND su.company_id = communication_messages.company_id "
        "AND su.status = 'active' "
        "AND su.role = communication_messages.sender_role "
        "AND t.company_id = communication_messages.company_id "
        "AND t.id = communication_messages.thread_id "
        "AND ((su.role = 'receptionist' AND t.channel_type IN ('visitor_reception', 'reception_admin')) "
        "OR (su.role = 'company_admin' AND t.channel_type IN ('reception_admin', 'company_platform')))))"
    )
    visitor_msg_insert = (
        "(communication_messages.sender_role = 'visitor' "
        f"AND {VISITOR_UUID} IS NOT NULL "
        f"AND communication_messages.sender_visitor_id = {VISITOR_UUID} "
        "AND communication_messages.sender_staff_user_id IS NULL "
        "AND communication_messages.sender_platform_manager_id IS NULL "
        f"AND {ACTIVE_VISITOR_CHECK} "
        "AND EXISTS (SELECT 1 FROM communication_threads t "
        "WHERE t.company_id = communication_messages.company_id "
        "AND t.id = communication_messages.thread_id "
        "AND t.channel_type = 'visitor_reception' "
        f"AND t.visitor_id = {VISITOR_UUID}))"
    )
    platform_msg_insert = (
        "(communication_messages.sender_role = 'platform_manager' "
        f"AND {ACTIVE_PLATFORM_CHECK} "
        f"AND communication_messages.sender_platform_manager_id = {PLATFORM_MANAGER_UUID} "
        "AND communication_messages.sender_visitor_id IS NULL "
        "AND communication_messages.sender_staff_user_id IS NULL "
        "AND EXISTS (SELECT 1 FROM communication_threads t "
        "WHERE t.company_id = communication_messages.company_id "
        "AND t.id = communication_messages.thread_id "
        "AND t.channel_type = 'company_platform'))"
    )

    op.execute(
        "CREATE POLICY communication_messages_insert ON communication_messages FOR INSERT "
        f"WITH CHECK ({staff_msg_insert} OR {visitor_msg_insert} OR {platform_msg_insert})"
    )


def downgrade():
    op.execute("DROP POLICY IF EXISTS communication_messages_insert ON communication_messages")
    op.execute("DROP POLICY IF EXISTS communication_messages_select ON communication_messages")
    op.execute("DROP POLICY IF EXISTS communication_threads_update ON communication_threads")
    op.execute("DROP POLICY IF EXISTS communication_threads_insert ON communication_threads")
    op.execute("DROP POLICY IF EXISTS communication_threads_select ON communication_threads")
    op.execute("DROP TRIGGER IF EXISTS communication_threads_protect_update ON communication_threads")
    op.execute("DROP FUNCTION IF EXISTS protect_communication_threads_update()")

    old_company = "company_id = NULLIF(current_setting('app.company_id', true), '')::uuid"
    old_visitor = "NULLIF(current_setting('app.visitor_id', true), '')::uuid"
    old_platform = (
        "current_setting('app.is_platform', true) = 'on' "
        "AND NULLIF(current_setting('app.platform_manager_id', true), '')::uuid IS NOT NULL"
    )
    old_pm_uuid = "NULLIF(current_setting('app.platform_manager_id', true), '')::uuid"

    op.execute(
        "CREATE POLICY communication_threads_select ON communication_threads FOR SELECT "
        f"USING (({old_company}) "
        f"OR (channel_type = 'visitor_reception' AND visitor_id = {old_visitor}) "
        f"OR (channel_type = 'company_platform' AND {old_platform}))"
    )
    op.execute(
        "CREATE POLICY communication_threads_insert ON communication_threads FOR INSERT "
        f"WITH CHECK ((({old_company}) AND channel_type IN ('visitor_reception', 'reception_admin', 'company_platform')) "
        f"OR (channel_type = 'visitor_reception' AND visitor_id = {old_visitor}) "
        f"OR (channel_type = 'company_platform' AND {old_platform}))"
    )
    op.execute(
        "CREATE POLICY communication_threads_update ON communication_threads FOR UPDATE "
        f"USING (({old_company}) "
        f"OR (channel_type = 'visitor_reception' AND visitor_id = {old_visitor}) "
        f"OR (channel_type = 'company_platform' AND {old_platform})) "
        f"WITH CHECK (({old_company}) "
        f"OR (channel_type = 'visitor_reception' AND visitor_id = {old_visitor}) "
        f"OR (channel_type = 'company_platform' AND {old_platform}))"
    )
    op.execute(
        "CREATE POLICY communication_messages_select ON communication_messages FOR SELECT "
        f"USING (({old_company}) "
        "OR EXISTS (SELECT 1 FROM communication_threads t "
        "WHERE t.company_id = communication_messages.company_id "
        "AND t.id = communication_messages.thread_id "
        "AND ((t.channel_type = 'visitor_reception' "
        f"AND t.visitor_id = {old_visitor}) "
        f"OR (t.channel_type = 'company_platform' AND {old_platform}))))"
    )
    op.execute(
        "CREATE POLICY communication_messages_insert ON communication_messages FOR INSERT "
        f"WITH CHECK ((({old_company}) AND sender_role IN ('receptionist', 'company_admin')) "
        "OR (sender_role = 'visitor' "
        f"AND sender_visitor_id = {old_visitor} "
        "AND EXISTS (SELECT 1 FROM communication_threads t "
        "WHERE t.company_id = communication_messages.company_id "
        "AND t.id = communication_messages.thread_id "
        "AND t.channel_type = 'visitor_reception' "
        f"AND t.visitor_id = {old_visitor})) "
        "OR (sender_role = 'platform_manager' "
        f"AND {old_platform} "
        f"AND sender_platform_manager_id = {old_pm_uuid} "
        "AND EXISTS (SELECT 1 FROM communication_threads t "
        "WHERE t.company_id = communication_messages.company_id "
        "AND t.id = communication_messages.thread_id "
        "AND t.channel_type = 'company_platform')))"
    )
