-- Standalone external subjects. Requires 005, never provisions local accounts.
BEGIN;

CREATE TABLE public.auth_identity_bindings (
    issuer text COLLATE "C" NOT NULL CHECK (
        char_length(issuer) BETWEEN 1 AND 256
        AND issuer !~ '[^!-~]'
        AND issuer ~* '^https://[^/:@?#][^/@?#]*(/[^?#]*)?$'
        AND position(chr(92) in issuer) = 0
    ),
    subject text COLLATE "C" NOT NULL CHECK (
        char_length(subject) BETWEEN 1 AND 256 AND subject !~ '[^!-~]'
    ),
    principal public.auth_identifier NOT NULL
        REFERENCES public.auth_identities (principal) ON UPDATE RESTRICT ON DELETE RESTRICT,
    active boolean NOT NULL DEFAULT false,
    PRIMARY KEY (issuer, subject)
);

-- Reserve each pair permanently, including while inactive. Only active can change.
CREATE FUNCTION public.reject_binding_replacement() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Identity bindings can only change active state'
        USING ERRCODE = '23514';
END;
$$;

CREATE TRIGGER preserve_binding
    BEFORE DELETE OR TRUNCATE OR UPDATE OF issuer, subject, principal
    ON public.auth_identity_bindings
    FOR EACH STATEMENT EXECUTE FUNCTION public.reject_binding_replacement();

COMMIT;
