# ClassHive API Documentation

> **Version:** 1.0.0 | **Base URL:** `http://<host>:<port>` | **Auth:** JWT Bearer Token

---

## Authentication

All protected endpoints require a `Authorization: Bearer <token>` header.  
Obtain the token from `POST /auth/login`.

**Token format:** JWT (HS256), payload contains `sub` (user ID) and `exp` (expiry).

---

## Response Envelope

All responses follow this pattern:

| Field | Type | Description |
|---|---|---|
| `message` | string | Human-readable result |
| `data` | object/array | Response payload (when applicable) |
| `detail` | string | Error message (on 4xx/5xx) |

---

## Modules

### 🔐 Authentication `/auth`

---

#### `POST /auth/login`
Authenticate user. Returns JWT token + permissions + institute info.

**Auth required:** ❌ No

**Request Body:**
```json
{
  "username": "admin123",
  "password": "admin123"
}
```

**Response `200`:**
```json
{
  "token": "<JWT access token>",
  "message": "Login successful",
  "user": {
    "username": "admin123",
    "email": "admin@school.com",
    "first_name": "John",
    "last_name": "Doe",
    "role": 2,
    "institute_id": 1,
    "academic_year": 3,
    "login_flag": 1
  },
  "permissions": [
    {
      "module_id": "1",
      "module_name": "Institute Management",
      "sub_modules": [
        { "id": 1, "name": "Add Institute" },
        { "id": 2, "name": "View Institute" }
      ]
    }
  ],
  "acadmic_year_flag": 1,
  "institute_name": "Springfield High",
  "institute_logo": "<base64-encoded PNG>"
}
```

**`acadmic_year_flag`**: `1` if at least one academic year exists for the institute, `0` otherwise. Use this to redirect the user to academic year setup.

**`login_flag`**: `0` = user has never changed their default password (show force-change prompt). `1` = password changed.

**Error responses:**
- `401` — Invalid credentials

---

#### `POST /auth/logout`
Invalidate the current session audit record.

**Auth required:** ❌ No (pass session token in body)

**Request Body:**
```json
{ "token": "<session-token-from-login-info>" }
```

**Response `200`:**
```json
{ "message": "Logout successful" }
```

---

#### `POST /auth/change_password`
Change the authenticated user's password.

**Auth required:** ✅ Yes

**Request Body:**
```json
{
  "old_password": "admin123",
  "new_password": "MyNewSecurePass@1"
}
```

**Response `200`:**
```json
{ "message": "Password changed successfully" }
```

**Error responses:**
- `401` — Invalid old password
- `404` — User not found

---

### 🏫 Institute `/institute`

---

#### `GET /institute/get_modules`
List all available system modules.

**Auth required:** ✅ Yes

**Response `200`:**
```json
{
  "message": "Modules retrieved successfully",
  "modules": [
    { "id": 1, "name": "Institute Management" },
    { "id": 2, "name": "Role Management" }
  ]
}
```

---

#### `POST /institute/add_module`
Create or update a system module.

**Auth required:** ✅ Yes

**Request Body:**
```json
{
  "id": null,
  "name": "Fee Management"
}
```
> Pass `id` to update an existing module, `null` to create.

**Response `201/200`:**
```json
{ "message": "Module added successfully" }
```

---

#### `GET /institute/get_sub_modules`
List all sub-modules with their parent module name.

**Auth required:** ✅ Yes

**Response `200`:**
```json
{
  "message": "Sub-modules retrieved successfully",
  "sub_modules": [
    { "id": 1, "module_id": 1, "name": "Add Institute", "module_name": "Institute Management" }
  ]
}
```

---

#### `POST /institute/add_sub_module`
Create or update a sub-module.

**Auth required:** ✅ Yes

**Request Body:**
```json
{
  "id": null,
  "module_id": 1,
  "name": "Archive Institute"
}
```

---

#### `GET /institute/get_roles`
List roles visible to the current user's institute.

**Auth required:** ✅ Yes

**Response `200`:**
```json
{
  "message": "Roles retrieved successfully",
  "roles": [
    {
      "id": 2,
      "name": "Admin",
      "description": null,
      "institute_id": 0,
      "system_role": true,
      "permission_count": 12,
      "user_count": 1,
      "status": 1
    }
  ]
}
```

---

#### `POST /institute/add_role`
Create or update a role with sub-module permissions.

**Auth required:** ✅ Yes

**Request Body:**
```json
{
  "id": null,
  "name": "Teacher",
  "description": "Teaching staff",
  "status": 1,
  "permission": [
    {
      "module_id": 4,
      "sub_module_ids": [14, 15]
    }
  ]
}
```

> Set `status: 0` to soft-delete a role and remove all its permissions.

---

#### `POST /institute/get_role_permissions`
Get full module/sub-module permission tree for a role, with `selected` flags.

**Auth required:** ✅ Yes

**Request Body:**
```json
{ "role_id": 3 }
```

**Response `200`:**
```json
{
  "message": "Role permissions retrieved successfully",
  "all_modules": [
    {
      "module_id": 4,
      "module_name": "School Course",
      "sub_modules": [
        { "id": 14, "name": "Add Course", "selected": true },
        { "id": 15, "name": "View Course", "selected": false }
      ]
    }
  ]
}
```

---

#### `POST /institute/add_institute`
Register a new institute. Auto-creates an Admin user with password `admin123` and sets up default role permissions.

**Auth required:** ✅ Yes (Super Admin only)

**Request Body:**
```json
{
  "name": "Springfield High School",
  "address": "123 Elm Street",
  "phone_number": "9876543210",
  "email": "admin@springfield.edu",
  "module_ids": [1, 2, 3, 4, 5, 6],
  "type": 0,
  "prefix": "SHS",
  "logo": "<base64-encoded PNG>",
  "website": "https://springfield.edu",
  "established_year": 1990
}
```

> `type`: `0` = school, `1` = college  
> `logo`: base64-encoded PNG string (optional)  
> `module_ids`: **JSON array** of integer module IDs to enable for this institute (validated against `modules` table)

**Response `201`:**
```json
{ "message": "Institute added successfully" }
```

---

#### `GET /institute/get_institutes`
List all institutes. `modules` field returns an array of enabled module IDs (from `institute_modules` join table).

**Auth required:** ✅ Yes (Super Admin)

---

#### `GET /institute/get_institute_modules`
Get the module/sub-module tree enabled for the current user's institute.

**Auth required:** ✅ Yes

---

### 📅 Academic Year `/academic_year`

---

#### `POST /academic_year/add_academic_year`
Create or update an academic year.

**Auth required:** ✅ Yes

**Request Body (create):**
```json
{
  "id": null,
  "start_date": "2024-04-01",
  "end_date": "2025-03-31",
  "status": 1
}
```

**Request Body (update/delete):**
```json
{
  "id": 3,
  "end_date": "2025-04-30",
  "status": 0
}
```

> `status: 0` = soft delete. Cannot delete the currently active academic year.  
> Name is auto-generated as `"2024-2025"`.

**Response `201`:**
```json
{
  "message": "Academic year created successfully",
  "data": { "id": 3, "name": "2024-2025" }
}
```

---

#### `GET /academic_year/get_acadmic_year`
List all academic years for the current institute.

**Auth required:** ✅ Yes

**Response `200`:**
```json
{
  "message": "Academic year fetched successfully",
  "current_academic_year": 3,
  "data": [
    {
      "id": 3,
      "name": "2024-2025",
      "start_date": "2024-04-01",
      "end_date": "2025-03-31",
      "duration_in_days": 364,
      "status": 1,
      "created_by_name": "John",
      "updated_by_name": "John"
    }
  ]
}
```

---

#### `POST /academic_year/set_current_academic_year`
Set the active academic year (Admin only).

**Auth required:** ✅ Yes (Admin role)

**Request Body:**
```json
{ "id": 4 }
```

---

### 📚 Course `/course`

---

#### `POST /course/create`
Create or update a course (class/grade).

**Auth required:** ✅ Yes

**Request Body (create):**
```json
{
  "id": null,
  "name": "Class 10",
  "status": 1
}
```

> `status: 0` = soft delete. Course names are automatically uppercased.

---

#### `POST /course/get_course`
Paginated list of courses for the current academic year.

**Auth required:** ✅ Yes

**Request Body:**
```json
{ "page": 1, "limit": 10 }
```

**Response `200`:**
```json
{
  "total": 3,
  "courses": [
    {
      "id": 1,
      "name": "CLASS 10",
      "academic_year_id": 3,
      "academic_year_name": "2024-2025",
      "student_count": 45,
      "section_count": 3,
      "status": 1,
      "created_by": "John Doe",
      "created_at": "2024-04-01 10:00:00"
    }
  ]
}
```

---

#### `GET /course/course_dd`
Dropdown list of all active courses for the current academic year.

**Auth required:** ✅ Yes

**Response `200`:**
```json
{ "courses": [{ "id": 1, "name": "CLASS 10" }] }
```

---

#### `POST /course/section_dd`
Dropdown list of sections, optionally filtered by course IDs.

**Auth required:** ✅ Yes

**Request Body:**
```json
{ "course_ids": [1, 2] }
```

**Response `200`:**
```json
{
  "message": "Success",
  "all_sections": [
    { "id": 1, "name": "A", "course_id": 1, "course_name": "CLASS 10", "capacity": 40 }
  ]
}
```

---

#### `POST /course/add_section`
Create or update a section. Can be created across multiple courses at once.

**Auth required:** ✅ Yes

**Request Body (create across 2 courses):**
```json
{
  "id": null,
  "name": "A",
  "courses": [1, 2],
  "capacity": 40,
  "status": 1
}
```

> When updating, `courses` must contain exactly 1 course ID.

---

#### `POST /course/get_section`
Paginated list of sections. Use `limit: -1` to fetch all.

**Auth required:** ✅ Yes

**Request Body:**
```json
{ "page": 1, "limit": 10 }
```

**Response `200`:**
```json
{
  "total": 5,
  "data": [
    {
      "id": 1,
      "name": "A",
      "course_id": 1,
      "course_name": "CLASS 10",
      "capacity": 40,
      "student_count": 38,
      "academic_year_name": "2024-2025",
      "status": 1
    }
  ]
}
```

---

### 📖 Subject `/subject`

---

#### `POST /subject/add_subjects/`
Add a subject to one or more courses/sections.

**Auth required:** ✅ Yes

**`subject_type` values:**

| Value | Meaning |
|---|---|
| `0` | Mandatory — entire course (all sections, section_id=0) |
| `1` | Mandatory — course-level (same as 0 in storage) |
| `2` | Optional — specific sections only |
| `3` | Elective — specific sections only |

**Request Body (mandatory subject for 2 courses):**
```json
{
  "name": "Mathematics",
  "code": "MATH101",
  "subject_type": 0,
  "course": [
    { "course_id": 1, "sections": [] },
    { "course_id": 2, "sections": [] }
  ]
}
```

**Request Body (optional subject for specific sections):**
```json
{
  "name": "Music",
  "code": "MUS001",
  "subject_type": 2,
  "course": [
    { "course_id": 1, "sections": [1, 2] }
  ]
}
```

---

### 👤 Users `/users`

---

#### `POST /users/adduser`
Add a new user (utility/admin endpoint).

**Auth required:** ✅ Yes

**Request Body:** Full `UserSchema` object with `password` (plain text — will be hashed).

---

## Common Error Codes

| Status | Meaning |
|---|---|
| `400` | Bad request / validation error |
| `401` | Unauthorized — missing or invalid JWT |
| `403` | Forbidden — insufficient permissions |
| `404` | Resource not found |
| `409` | Conflict — duplicate resource |
| `500` | Internal server error |

---

## Notes for Frontend Integration

1. **Store the JWT** from `POST /auth/login` → `token` field in `localStorage` or a secure cookie.
2. **Send with every request:** `Authorization: Bearer <token>`
3. **Check `login_flag`:** If `0`, redirect user to change-password screen immediately after login.
4. **Check `acadmic_year_flag`:** If `0`, redirect Admin to create an academic year before allowing other operations.
5. **Permissions array** from login response drives sidebar/menu visibility. Check `sub_modules` list for granular button-level control.
6. **Institute logo** is returned as a raw base64 string — prepend `data:image/png;base64,` to display inline.
7. **Pagination:** All list endpoints accept `{ "page": 1, "limit": 10 }`. `total` in the response is total *pages*, not total *records*.
8. **Multi-tenant emails:** The same email address can be registered in different institutes — uniqueness is enforced per-institute, not globally.
