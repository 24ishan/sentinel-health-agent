-- Standalone only. Apply explicitly to a separately authorized PostgreSQL database.
BEGIN;

CREATE TABLE public.agent_conversations (
    id uuid PRIMARY KEY,
    organization varchar(128) COLLATE "C" NOT NULL CHECK (length(organization) > 0),
    principal varchar(128) COLLATE "C" NOT NULL CHECK (length(principal) > 0),
    patient varchar(128) COLLATE "C" NOT NULL CHECK (length(patient) > 0),
    permissions text[] NOT NULL CHECK (cardinality(permissions) BETWEEN 1 AND 3),
    active boolean NOT NULL DEFAULT true,
    generation bigint NOT NULL DEFAULT 0 CHECK (generation >= 0),
    completed_generation bigint NOT NULL DEFAULT 0,
    history text[] NOT NULL DEFAULT '{}',
    lease_token uuid,
    lease_expires_at timestamptz,
    CHECK (completed_generation BETWEEN 0 AND generation),
    CHECK ((lease_token IS NULL) = (lease_expires_at IS NULL)),
    CHECK (lease_token IS NULL OR generation > completed_generation),
    CHECK (cardinality(history) <= 32 AND cardinality(history) % 2 = 0
        AND array_position(history, NULL) IS NULL
        AND length(array_to_string(history, '')) <= 8192),
    CHECK ((completed_generation = 0) = (cardinality(history) = 0)),
    CHECK (active OR (lease_token IS NULL AND completed_generation = 0))
);

CREATE FUNCTION public.guard_agent_conversation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT OLD.active OR
       (NEW.id, NEW.organization, NEW.principal, NEW.patient, NEW.permissions)
       IS DISTINCT FROM
       (OLD.id, OLD.organization, OLD.principal, OLD.patient, OLD.permissions)
       OR NEW.generation < OLD.generation THEN
        RAISE EXCEPTION 'Invalid conversation lifecycle change';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER guard_agent_conversation
BEFORE UPDATE ON public.agent_conversations
FOR EACH ROW EXECUTE FUNCTION public.guard_agent_conversation();

COMMIT;
