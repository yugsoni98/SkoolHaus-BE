# ClassHive — Entity Relationship Diagram (v2 — Optimized)

```mermaid
erDiagram
    MODULES {
        int id PK
        varchar name
    }

    SUB_MODULES {
        int id PK
        int module_id FK
        varchar name
    }

    INSTITUTE_MODULES {
        int institute_id PK_FK
        int module_id PK_FK
    }

    ROLES {
        int id PK
        varchar name
        varchar description
        int institute_id
        smallint status
        int created_by
        int updated_by
        timestamp created_at
        timestamp updated_at
    }

    ROLE_SUB_MODULE_PERMISSION {
        int id PK
        int role_id FK
        int sub_module_id FK
        int institute_id FK
        int created_by
        int updated_by
        timestamp created_at
        timestamp updated_at
    }

    INSTITUTES {
        int id PK
        varchar name
        varchar address
        varchar phone_number
        varchar email
        smallint type
        varchar prefix
        varchar logo
        varchar website
        int established_year
        smallint status
        int created_by
        int updated_by
        timestamp created_at
        timestamp updated_at
    }

    USERS {
        int id PK
        varchar username
        varchar email
        varchar password
        varchar first_name
        varchar middle_name
        varchar last_name
        int role FK
        timestamptz last_login
        text address
        varchar phone_number
        date dob
        varchar gender
        varchar blood_group
        smallint login_flag
        int academic_year FK
        int institute_id FK
        smallint status
        int created_by
        int updated_by
    }

    STUDENTS {
        int id PK
        int user_id FK
        varchar admission_no
        int class_id FK
        int section_id FK
        varchar father_name
        varchar mother_name
        varchar guardian_name
        smallint rte
        int institute_id FK
        smallint status
        int created_by
        int updated_by
    }

    PARENTS {
        int id PK
        int parent_user_id FK
        int student_user_id FK
        varchar relation
        varchar phone
        varchar occupation
        int institute_id FK
        smallint status
    }

    LOGIN_INFO {
        int id PK
        int user_id FK
        varchar ipaddress
        varchar browser
        varchar device
        varchar token
        smallint is_active
        timestamp created_at
        timestamp updated_at
    }

    ACADEMIC_YEAR {
        int id PK
        varchar name
        date start_date
        date end_date
        int institute_id FK
        smallint status
        int created_by
        int updated_by
    }

    COURSE {
        int id PK
        varchar name
        int institute_id FK
        int academic_year FK
        smallint status
        int created_by
        int updated_by
    }

    SECTION {
        int id PK
        varchar name
        int course_id FK
        int capacity
        int institute_id FK
        int academic_year FK
        smallint status
        int created_by
        int updated_by
    }

    SUBJECTS {
        int id PK
        varchar name
        varchar code
        smallint subject_type
        int course_id FK
        int section_id
        int institute_id FK
        int academic_year FK
        smallint status
        int created_by
        int updated_by
    }

    %% Module hierarchy
    MODULES                    ||--o{ SUB_MODULES                  : "has"
    MODULES                    ||--o{ INSTITUTE_MODULES             : "enabled via"
    INSTITUTES                 ||--o{ INSTITUTE_MODULES             : "enables"

    %% RBAC
    ROLES                      ||--o{ ROLE_SUB_MODULE_PERMISSION    : "has"
    SUB_MODULES                ||--o{ ROLE_SUB_MODULE_PERMISSION    : "granted to"

    %% Multi-tenancy root
    INSTITUTES                 ||--o{ ROLES                         : "scoped to"
    INSTITUTES                 ||--o{ USERS                         : "has"
    INSTITUTES                 ||--o{ STUDENTS                      : "has"
    INSTITUTES                 ||--o{ PARENTS                       : "has"
    INSTITUTES                 ||--o{ ACADEMIC_YEAR                 : "has"
    INSTITUTES                 ||--o{ COURSE                        : "has"
    INSTITUTES                 ||--o{ SECTION                       : "has"
    INSTITUTES                 ||--o{ SUBJECTS                      : "has"

    %% User hierarchy
    ROLES                      ||--o{ USERS                         : "assigned to"
    USERS                      ||--o| STUDENTS                      : "profile"
    USERS                      ||--o{ PARENTS                       : "as parent"
    USERS                      ||--o{ LOGIN_INFO                    : "sessions"

    %% Academic hierarchy
    ACADEMIC_YEAR              ||--o{ COURSE                        : "contains"
    ACADEMIC_YEAR              ||--o{ SECTION                       : "contains"
    ACADEMIC_YEAR              ||--o{ SUBJECTS                      : "contains"
    COURSE                     ||--o{ SECTION                       : "has"
    COURSE                     ||--o{ SUBJECTS                      : "has"
    SECTION                    ||--o{ SUBJECTS                      : "optional"
    COURSE                     ||--o{ STUDENTS                      : "enrolled"
    SECTION                    ||--o{ STUDENTS                      : "enrolled"
```

---

## Table Overview

| Table | Purpose | Key Constraint |
|---|---|---|
| `modules` | System feature modules | `name` UNIQUE |
| `sub_modules` | Sub-features of modules | FK → `modules` |
| `institute_modules` | Which modules each institute enables | Composite PK `(institute_id, module_id)` |
| `roles` | Roles (system or institute-scoped) | `institute_id=0` = global |
| `role_sub_module_permission` | Join: role ↔ sub-module per institute | UNIQUE `(role_id, sub_module_id, institute_id)` |
| `institutes` | Root tenant entity | `name` UNIQUE |
| `users` | All user types | UNIQUE `(email, institute_id)`, UNIQUE `(username, institute_id)` |
| `students` | Extended student profile | UNIQUE `(admission_no, institute_id)` |
| `parents` | Parent ↔ student link | UNIQUE `(student_user_id, parent_user_id)` |
| `login_info` | Session audit trail | FK → `users` |
| `academic_year` | Academic sessions | UNIQUE `(name, institute_id)`, CHECK `end > start` |
| `course` | Grade/class | UNIQUE `(name, institute_id, academic_year)` |
| `section` | Division within a course | UNIQUE `(name, course_id, academic_year)` |
| `subjects` | Subjects per course/section | `section_id=0` = course-wide |

---

## Index Strategy

| Index | Columns | Type | Why |
|---|---|---|---|
| `idx_users_institute_status` | `(institute_id, status)` | Composite | Every user list query |
| `idx_users_active` | `(institute_id) WHERE status=1` | Partial | Active-only queries |
| `idx_course_institute_ay_status` | `(institute_id, academic_year, status)` | Composite | Course list queries |
| `idx_course_active` | `(institute_id, academic_year) WHERE status=1` | Partial | Active courses only |
| `idx_section_course_ay` | `(course_id, academic_year, status)` | Composite | Section list queries |
| `idx_section_active` | `(course_id, academic_year) WHERE status=1` | Partial | Active sections only |
| `idx_subjects_course_section` | `(course_id, section_id, academic_year)` | Composite | Subject lookups |
| `idx_students_class_section` | `(class_id, section_id, institute_id)` | Composite | Enrollment counts |
| `idx_students_active` | `(institute_id, class_id) WHERE status=1` | Partial | Active students |
| `idx_role_perm_role_institute` | `(role_id, institute_id)` | Composite | Permission checks on login |
| `idx_login_info_user_active` | `(user_id, is_active)` | Composite | Logout queries |
| `idx_academic_year_active` | `(institute_id) WHERE status=1` | Partial | Active year lookup |

---

## Model Mixin Hierarchy

```
TimestampMixin          → created_at, updated_at
  └── AuditMixin        → + created_by, updated_by, status
        └── InstituteMixin  → + institute_id
              └── AcademicMixin   → + academic_year
```

## Key Design Decisions

| Decision | Rationale |
|---|---|
| `institute_modules` join table | Replaces comma-string `module_ids`; fully queryable, indexable, FK-safe |
| `UNIQUE(email, institute_id)` | Same person can register across institutes |
| `UNIQUE(admission_no, institute_id)` | Admission numbers are per-institute |
| Partial indexes (`WHERE status=1`) | Speeds up all active-record queries without full scan |
| FK constraints everywhere | Prevents orphaned records at DB level |
| CHECK constraints on `status`, `type`, `gender` | Documents valid values in schema |
| `section_id=0` for mandatory subjects | Course-wide subjects without a NULL FK |
| `institute_id=0` for system roles | Distinguishes global vs institute-specific roles |
| JWT stateless auth | No per-request token DB lookup |
| `login_info` kept | Logout revocation + audit trail |
