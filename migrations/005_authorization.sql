-- Standalone authorization registry. No clinical table dependency or backfill.
BEGIN;

-- Exact comparison and no silent varchar truncation. The reader also validates
-- the full Unicode identifier rules from the authorization contracts.
CREATE DOMAIN public.auth_identifier AS text COLLATE "C"
    CHECK (char_length(VALUE) BETWEEN 1 AND 128
           AND VALUE COLLATE "C" !~ '[[:space:][:cntrl:]]');

CREATE TABLE public.auth_identities (
    principal public.auth_identifier PRIMARY KEY,
    active boolean NOT NULL DEFAULT false
);

CREATE TABLE public.auth_organizations (
    organization public.auth_identifier PRIMARY KEY,
    active boolean NOT NULL DEFAULT false
);

CREATE TABLE public.auth_memberships (
    organization public.auth_identifier NOT NULL
        REFERENCES public.auth_organizations (organization) ON DELETE RESTRICT,
    principal public.auth_identifier NOT NULL
        REFERENCES public.auth_identities (principal) ON DELETE RESTRICT,
    role_name public.auth_identifier NOT NULL,
    active boolean NOT NULL DEFAULT false,
    PRIMARY KEY (organization, principal)
);

CREATE TABLE public.auth_patient_owners (
    patient public.auth_identifier PRIMARY KEY,
    organization public.auth_identifier NOT NULL
        REFERENCES public.auth_organizations (organization) ON DELETE RESTRICT,
    active boolean NOT NULL DEFAULT false,
    UNIQUE (organization, patient)
);

CREATE TABLE public.auth_patient_grants (
    organization public.auth_identifier NOT NULL,
    principal public.auth_identifier NOT NULL,
    patient public.auth_identifier NOT NULL,
    active boolean NOT NULL DEFAULT false,
    PRIMARY KEY (organization, principal, patient),
    FOREIGN KEY (organization, principal)
        REFERENCES public.auth_memberships (organization, principal) ON DELETE RESTRICT,
    FOREIGN KEY (organization, patient)
        REFERENCES public.auth_patient_owners (organization, patient) ON DELETE RESTRICT
);

COMMIT;
