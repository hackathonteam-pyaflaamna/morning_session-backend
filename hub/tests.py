from datetime import timedelta

from django.test import override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from .models import SessionDay, User


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class HubAPITests(APITestCase):
    def setUp(self):
        self.anon = APIClient()
        self.admin_client = APIClient()
        self.advisor1_client = APIClient()
        self.advisor2_client = APIClient()
        self.intern1_client = APIClient()
        self.intern2_client = APIClient()
        self.intern3_client = APIClient()

        self.admin = User.objects.create_superuser(
            "admin@test.com",
            "StrongPass123!",
            first_name="Admin",
            last_name="User",
        )
        token = self._login("admin@test.com", "StrongPass123!")["access"]
        self.admin_client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def _login(self, email, password):
        res = self.anon.post(
            "/api/auth/token/",
            {"email": email, "password": password},
            format="json",
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        return res.data

    def _create_advisors_and_interns(self):
        r1 = self.admin_client.post(
            "/api/advisors/",
            {"name": "Alice Advisor", "email": "alice@test.com", "password": "StrongPass123!"},
            format="json",
        )
        self.assertEqual(r1.status_code, status.HTTP_201_CREATED)
        self.adv1_id = r1.data["id"]

        r2 = self.admin_client.post(
            "/api/advisors/",
            {"name": "Bob Advisor", "email": "bob@test.com", "password": "StrongPass123!"},
            format="json",
        )
        self.assertEqual(r2.status_code, status.HTTP_201_CREATED)
        self.adv2_id = r2.data["id"]

        for email, client in (
            ("alice@test.com", self.advisor1_client),
            ("bob@test.com", self.advisor2_client),
        ):
            tok = self._login(email, "StrongPass123!")["access"]
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {tok}")

        i1 = self.admin_client.post(
            "/api/interns/",
            {"name": "Intern One", "email": "int1@test.com", "password": "StrongPass123!", "advisor_id": self.adv1_id},
            format="json",
        )
        self.assertEqual(i1.status_code, status.HTTP_201_CREATED)
        self.int1_id = i1.data["id"]

        i2 = self.admin_client.post(
            "/api/interns/",
            {"name": "Intern Two", "email": "int2@test.com", "password": "StrongPass123!", "advisor_id": self.adv1_id},
            format="json",
        )
        self.assertEqual(i2.status_code, status.HTTP_201_CREATED)
        self.int2_id = i2.data["id"]

        i3 = self.admin_client.post(
            "/api/interns/",
            {"name": "Intern Three", "email": "int3@test.com", "password": "StrongPass123!", "advisor_id": self.adv2_id},
            format="json",
        )
        self.assertEqual(i3.status_code, status.HTTP_201_CREATED)
        self.int3_id = i3.data["id"]

        for email, client in (
            ("int1@test.com", self.intern1_client),
            ("int2@test.com", self.intern2_client),
            ("int3@test.com", self.intern3_client),
        ):
            tok = self._login(email, "StrongPass123!")["access"]
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {tok}")

    def test_auth_and_settings_endpoints(self):
        self.assertEqual(self.anon.get("/api/auth/me/").status_code, 401)

        bad_login = self.anon.post(
            "/api/auth/token/",
            {"email": "admin@test.com", "password": "wrong"},
            format="json",
        )
        self.assertEqual(bad_login.status_code, 401)

        tokens = self._login("admin@test.com", "StrongPass123!")
        me = self.admin_client.get("/api/auth/me/")
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.data["email"], "admin@test.com")
        self.assertEqual(me.data["role"], "ADMIN")

        refreshed = self.anon.post(
            "/api/auth/token/refresh/",
            {"refresh": tokens["refresh"]},
            format="json",
        )
        self.assertEqual(refreshed.status_code, 200)
        self.assertIn("access", refreshed.data)

        logout = self.anon.post(
            "/api/auth/logout/",
            {"refresh": tokens["refresh"]},
            format="json",
        )
        self.assertEqual(logout.status_code, 200)
        self.assertEqual(
            self.anon.post("/api/auth/token/refresh/", {"refresh": tokens["refresh"]}, format="json").status_code,
            401,
        )

        settings_res = self.admin_client.get("/api/settings/")
        self.assertEqual(settings_res.status_code, 200)
        self.assertEqual(settings_res.data["working_days"], [0, 1, 2, 3, 4, 5])
        self.assertEqual(
            self.admin_client.patch("/api/settings/", {"extension_limit": 3}, format="json").status_code,
            200,
        )
        self.assertEqual(
            self.admin_client.patch("/api/settings/", {"working_days": [7]}, format="json").status_code,
            400,
        )
        self.assertEqual(
            self.admin_client.patch("/api/settings/", {"normal_slot_types": ["Host", "Host"]}, format="json").status_code,
            400,
        )

    def test_advisors_interns_and_input_validation(self):
        self._create_advisors_and_interns()

        self.assertEqual(self.advisor1_client.patch("/api/settings/", {"extension_limit": 1}, format="json").status_code, 403)
        self.assertEqual(len(self.admin_client.get("/api/advisors/").data), 2)
        self.assertEqual(len(self.advisor1_client.get("/api/advisors/").data), 1)
        self.assertEqual(self.intern1_client.get("/api/advisors/").status_code, 403)

        self.assertEqual(
            self.admin_client.patch(f"/api/advisors/{self.adv1_id}/", {"name": "Alice Updated"}, format="json").status_code,
            200,
        )
        self.assertEqual(
            self.admin_client.patch(f"/api/advisors/{self.adv1_id}/", {"queue_order": 5}, format="json").status_code,
            400,
        )
        self.assertEqual(
            self.admin_client.patch(f"/api/advisors/{self.adv1_id}/", {"active": "false"}, format="json").status_code,
            400,
        )

        # Reorder advisors & invalid UUID guard
        reorder = self.admin_client.patch(
            "/api/advisors/order/",
            {"ordered_ids": [self.adv2_id, self.adv1_id]},
            format="json",
        )
        self.assertEqual(reorder.status_code, 200)
        self.assertEqual(reorder.data[0]["id"], self.adv2_id)

        self.assertEqual(
            self.admin_client.patch("/api/advisors/order/", {"ordered_ids": ["bad-uuid", self.adv1_id]}, format="json").status_code,
            400,
        )

        # Interns scoping, update & edge-case guards
        self.assertEqual(self.admin_client.get("/api/interns/").data["count"], 3)
        self.assertEqual(self.advisor1_client.get("/api/interns/").data["count"], 2)
        self.assertEqual(self.intern1_client.get("/api/interns/").data["count"], 1)

        self.assertEqual(
            self.admin_client.post(
                "/api/interns/",
                {"name": "Bad", "email": "bad@test.com", "password": "StrongPass123!", "advisor_id": "not-a-uuid"},
                format="json",
            ).status_code,
            400,
        )
        self.assertEqual(
            self.admin_client.patch(
                f"/api/interns/{self.int1_id}/",
                {"rotation_order": "abc"},
                format="json",
            ).status_code,
            400,
        )
        self.assertEqual(
            self.admin_client.patch(
                f"/api/interns/{self.int1_id}/",
                {"rotation_order": 0},
                format="json",
            ).status_code,
            400,
        )
        self.assertEqual(
            self.admin_client.patch(
                f"/api/interns/{self.int1_id}/",
                {"active": "no"},
                format="json",
            ).status_code,
            400,
        )
        self.assertEqual(
            self.admin_client.patch(
                f"/api/interns/{self.int1_id}/",
                {"advisor_id": "bad-uuid"},
                format="json",
            ).status_code,
            400,
        )

        # Bulk import & validation
        imp_ok = self.admin_client.post(
            "/api/interns/import/",
            {
                "interns": [
                    {"name": "Intern Four", "email": "int4@test.com", "password": "StrongPass123!", "advisor_id": self.adv1_id},
                    {"name": "Intern Five", "email": "int5@test.com", "password": "StrongPass123!", "advisor_id": self.adv2_id},
                ]
            },
            format="json",
        )
        self.assertEqual(imp_ok.status_code, 201)
        self.assertEqual(imp_ok.data["created_count"], 2)

        imp_bad_row = self.admin_client.post(
            "/api/interns/import/",
            {"interns": ["not-a-dict"]},
            format="json",
        )
        self.assertEqual(imp_bad_row.status_code, 400)

        imp_rollback = self.admin_client.post(
            "/api/interns/import/",
            {
                "interns": [
                    {"name": "Intern Six", "email": "int6@test.com", "password": "StrongPass123!", "advisor_id": self.adv1_id},
                    {"name": "Dup", "email": "int1@test.com", "password": "StrongPass123!", "advisor_id": self.adv1_id},
                ]
            },
            format="json",
        )
        self.assertEqual(imp_rollback.status_code, 400)
        self.assertFalse(User.objects.filter(email="int6@test.com").exists())

        # Advisor can create, edit, and delete his own interns (but not others')
        adv_created = self.advisor1_client.post(
            "/api/interns/",
            {"name": "Adv Intern", "email": "advint@test.com", "password": "StrongPass123!"},
            format="json",
        )
        self.assertEqual(adv_created.status_code, 201)
        self.assertEqual(adv_created.data["advisor_id"], self.adv1_id)
        adv_int_id = adv_created.data["id"]

        self.assertEqual(
            self.advisor1_client.post(
                "/api/interns/",
                {"name": "Wrong Group", "email": "wg@test.com", "password": "StrongPass123!", "advisor_id": self.adv2_id},
                format="json",
            ).status_code,
            403,
        )
        self.assertEqual(
            self.intern1_client.post(
                "/api/interns/",
                {"name": "No Perm", "email": "np@test.com", "password": "StrongPass123!"},
                format="json",
            ).status_code,
            403,
        )

        adv_edited = self.advisor1_client.patch(
            f"/api/interns/{adv_int_id}/",
            {"name": "Adv Intern Updated", "active": False},
            format="json",
        )
        self.assertEqual(adv_edited.status_code, 200)
        self.assertEqual(adv_edited.data["name"], "Adv Intern Updated")
        self.assertFalse(adv_edited.data["active"])

        self.assertEqual(
            self.advisor1_client.patch(
                f"/api/interns/{adv_int_id}/",
                {"advisor_id": self.adv2_id},
                format="json",
            ).status_code,
            403,
        )
        self.assertEqual(
            self.advisor1_client.patch(
                f"/api/interns/{self.int3_id}/",
                {"name": "Other Group"},
                format="json",
            ).status_code,
            404,
        )
        self.assertEqual(
            self.advisor1_client.delete(f"/api/interns/{self.int3_id}/").status_code,
            404,
        )
        self.assertEqual(
            self.intern1_client.delete(f"/api/interns/{adv_int_id}/").status_code,
            403,
        )
        self.assertEqual(
            self.advisor1_client.delete(f"/api/interns/{adv_int_id}/").status_code,
            204,
        )

        # Admin can delete advisors & interns; advisor cannot delete advisors
        self.assertEqual(
            self.advisor1_client.delete(f"/api/advisors/{self.adv1_id}/").status_code,
            403,
        )
        self.assertEqual(
            self.admin_client.delete(f"/api/interns/{self.int2_id}/").status_code,
            204,
        )
        self.assertEqual(
            self.admin_client.delete(f"/api/advisors/{self.adv2_id}/").status_code,
            204,
        )

    def test_sessions_slots_extensions_holidays_notifications_audit_analytics(self):
        self._create_advisors_and_interns()
        today = timezone.localdate()
        day1 = today + timedelta(days=5)
        day2 = today + timedelta(days=6)
        gen_start = today + timedelta(days=10)
        gen_end = gen_start + timedelta(days=6)

        s1 = self.admin_client.post(
            "/api/sessions/",
            {"date": day1.isoformat(), "day_type": "normal"},
            format="json",
        )
        self.assertEqual(s1.status_code, 201)
        sess1_id = s1.data["id"]
        slot1_id = s1.data["slots"][0]["id"]
        slot2_id = s1.data["slots"][1]["id"]

        self.assertEqual(
            self.admin_client.post("/api/sessions/", {"date": day1.isoformat(), "day_type": "normal"}, format="json").status_code,
            400,
        )
        gen_res = self.admin_client.post(
            "/api/sessions/generate/",
            {"from": gen_start.isoformat(), "to": gen_end.isoformat()},
            format="json",
        )
        self.assertEqual(gen_res.status_code, 201)
        self.assertEqual(gen_res.data["created_count"], 6)
        self.assertEqual(
            self.admin_client.get(f"/api/sessions/?from={day1.isoformat()}&to={day1.isoformat()}&day_type=normal").data["count"],
            1,
        )

        # Assign, invalid UUID guard, privacy, acknowledge, swap, unassign, auto-fill, complete, lock/unlock
        self.assertEqual(
            self.advisor1_client.post(f"/api/sessions/{sess1_id}/slots/{slot1_id}/assign/", {"intern_id": self.int1_id}, format="json").status_code,
            200,
        )
        self.assertEqual(
            self.advisor1_client.post(f"/api/sessions/{sess1_id}/slots/{slot2_id}/assign/", {"intern_id": self.int3_id}, format="json").status_code,
            403,
        )
        self.assertEqual(
            self.admin_client.post(f"/api/sessions/{sess1_id}/slots/{slot2_id}/assign/", {"intern_id": "bad-uuid"}, format="json").status_code,
            400,
        )
        self.assertEqual(
            self.advisor1_client.post(f"/api/sessions/{sess1_id}/slots/{slot2_id}/assign/", {"intern_id": self.int2_id}, format="json").status_code,
            200,
        )

        priv = self.intern1_client.get(f"/api/sessions/{sess1_id}/")
        self.assertEqual(priv.data["slots"][0]["intern_id"], self.int1_id)
        self.assertEqual(priv.data["slots"][0]["advisor_id"], self.adv1_id)
        self.assertIsNone(priv.data["slots"][1]["intern_id"])
        self.assertIsNone(priv.data["slots"][1]["advisor_id"])
        self.assertTrue(priv.data["slots"][1]["assigned"])

        self.assertEqual(
            self.intern2_client.post(f"/api/sessions/{sess1_id}/slots/{slot1_id}/acknowledge/", {}, format="json").status_code,
            403,
        )
        ack = self.intern1_client.post(f"/api/sessions/{sess1_id}/slots/{slot1_id}/acknowledge/", {}, format="json")
        self.assertEqual(ack.status_code, 200)
        self.assertEqual(ack.data["status"], "Acknowledged")

        self.assertEqual(
            self.admin_client.post(f"/api/sessions/{sess1_id}/swap/", {"slot_a_id": "bad", "slot_b_id": slot2_id}, format="json").status_code,
            400,
        )
        swapped = self.advisor1_client.post(
            f"/api/sessions/{sess1_id}/swap/",
            {"slot_a_id": slot1_id, "slot_b_id": slot2_id},
            format="json",
        )
        self.assertEqual(swapped.status_code, 200)
        self.assertEqual(swapped.data["slots"][0]["intern_id"], self.int2_id)
        self.assertEqual(swapped.data["slots"][1]["intern_id"], self.int1_id)

        self.assertEqual(
            self.advisor1_client.post(f"/api/sessions/{sess1_id}/slots/{slot2_id}/assign/", {"intern_id": None}, format="json").status_code,
            200,
        )
        autofill = self.admin_client.post(f"/api/sessions/{sess1_id}/auto-fill/", {}, format="json")
        self.assertEqual(autofill.status_code, 200)
        self.assertEqual(autofill.data["assigned_count"], 2)

        complete = self.advisor1_client.post(
            f"/api/sessions/{sess1_id}/slots/{slot1_id}/complete/",
            {"status": "presented", "note": None},
            format="json",
        )
        self.assertEqual(complete.status_code, 200)
        self.assertEqual(complete.data["status"], "Presented")

        self.assertEqual(self.admin_client.post(f"/api/sessions/{sess1_id}/lock/", {}, format="json").status_code, 200)
        self.assertEqual(
            self.advisor1_client.post(f"/api/sessions/{sess1_id}/slots/{slot2_id}/assign/", {"intern_id": self.int1_id}, format="json").status_code,
            400,
        )
        self.assertEqual(self.admin_client.post(f"/api/sessions/{sess1_id}/unlock/", {}, format="json").status_code, 200)

        # Extensions on day2
        s2 = self.admin_client.post("/api/sessions/", {"date": day2.isoformat(), "day_type": "normal"}, format="json")
        sess2_id = s2.data["id"]
        s2_slot1 = s2.data["slots"][0]["id"]
        s2_slot2 = s2.data["slots"][1]["id"]
        self.admin_client.post(f"/api/sessions/{sess2_id}/slots/{s2_slot1}/assign/", {"intern_id": self.int1_id}, format="json")
        self.admin_client.post(f"/api/sessions/{sess2_id}/slots/{s2_slot2}/assign/", {"intern_id": self.int2_id}, format="json")

        ext = self.intern1_client.post(
            "/api/extensions/",
            {"session_date": day2.isoformat(), "reason": "Sick leave"},
            format="json",
        )
        self.assertEqual(ext.status_code, 201)
        ext_id = ext.data["id"]

        # Duplicate pending extension returns 400 (not 500)
        dup_ext = self.intern1_client.post(
            "/api/extensions/",
            {"session_date": day2.isoformat(), "reason": "Duplicate"},
            format="json",
        )
        self.assertEqual(dup_ext.status_code, 400)

        self.assertEqual(
            self.intern3_client.post("/api/extensions/", {"session_date": day2.isoformat(), "reason": "Not assigned"}, format="json").status_code,
            400,
        )
        self.assertEqual(len(self.advisor1_client.get("/api/extensions/?status=pending").data), 1)
        self.assertEqual(self.intern1_client.get(f"/api/extensions/{ext_id}/").status_code, 200)
        self.assertEqual(
            self.advisor2_client.post(f"/api/extensions/{ext_id}/decision/", {"decision": "approve"}, format="json").status_code,
            403,
        )
        dec = self.advisor1_client.post(
            f"/api/extensions/{ext_id}/decision/",
            {"decision": "approve", "comment": None},
            format="json",
        )
        self.assertEqual(dec.status_code, 200)
        self.assertEqual(dec.data["status"], "Approved")

        # Holidays
        hol_date = today + timedelta(days=20)
        self.admin_client.post("/api/sessions/", {"date": hol_date.isoformat(), "day_type": "normal"}, format="json")
        hol = self.admin_client.post(
            "/api/holidays/",
            {"date": hol_date.isoformat(), "name": "Holiday", "type": "company"},
            format="json",
        )
        self.assertEqual(hol.status_code, 201)
        hol_id = hol.data["id"]
        self.assertEqual(
            self.admin_client.post("/api/holidays/", {"date": day1.isoformat(), "name": "Busy", "type": "company"}, format="json").status_code,
            400,
        )
        self.assertEqual(self.intern1_client.get("/api/holidays/").status_code, 200)
        self.assertEqual(self.admin_client.patch(f"/api/holidays/{hol_id}/", {"name": "Updated"}, format="json").status_code, 200)
        self.assertEqual(self.admin_client.delete(f"/api/holidays/{hol_id}/").status_code, 204)
        self.assertEqual(SessionDay.objects.get(date=hol_date).slots.count(), 9)

        # Notifications
        notifs = self.intern1_client.get("/api/notifications/")
        self.assertEqual(notifs.status_code, 200)
        self.assertGreater(len(notifs.data), 0)
        nid = notifs.data[0]["id"]
        self.assertEqual(self.intern1_client.patch(f"/api/notifications/{nid}/", {"read": True}, format="json").status_code, 200)
        self.assertEqual(self.intern1_client.patch(f"/api/notifications/{nid}/", {"read": "yes"}, format="json").status_code, 400)
        self.assertEqual(self.intern1_client.post("/api/notifications/read-all/", {}, format="json").status_code, 200)

        # Audit log & Analytics + invalid UUID guards
        self.assertEqual(self.intern1_client.get("/api/audit-log/").status_code, 403)
        self.assertEqual(self.admin_client.get("/api/audit-log/").status_code, 200)
        self.assertEqual(self.admin_client.get("/api/audit-log/?actor_id=not-a-uuid").status_code, 400)

        self.assertEqual(self.intern1_client.get("/api/analytics/").status_code, 403)
        self.assertEqual(self.admin_client.get("/api/analytics/").status_code, 200)
        self.assertEqual(self.advisor1_client.get("/api/analytics/").status_code, 200)
        self.assertEqual(self.admin_client.get("/api/analytics/?cycle_id=not-a-uuid").status_code, 400)

    def test_picker_endpoints(self):
        self._create_advisors_and_interns()
        random_day = timezone.localdate() + timedelta(days=7)
        self.assertEqual(
            self.admin_client.post("/api/sessions/", {"date": random_day.isoformat(), "day_type": "random"}, format="json").status_code,
            201,
        )

        state = self.admin_client.get(f"/api/picker/state/?date={random_day.isoformat()}")
        self.assertEqual(state.status_code, 200)
        self.assertEqual(state.data["current_slot"], "Host")

        intern_state = self.intern1_client.get(f"/api/picker/state/?date={random_day.isoformat()}")
        self.assertEqual(intern_state.status_code, 200)
        self.assertTrue(any(row["intern_name"] == "Intern" for row in intern_state.data["attendance"]))

        self.assertEqual(
            self.admin_client.post("/api/picker/spin/", {"date": random_day.isoformat()}, format="json").status_code,
            400,
        )
        att = self.advisor1_client.put(
            f"/api/picker/attendance/?date={random_day.isoformat()}",
            {"present_ids": [self.int1_id, self.int2_id]},
            format="json",
        )
        self.assertEqual(att.status_code, 200)
        self.assertEqual(
            self.advisor1_client.put(
                f"/api/picker/attendance/?date={random_day.isoformat()}",
                {"present_ids": [self.int3_id]},
                format="json",
            ).status_code,
            403,
        )

        spin = self.advisor1_client.post(
            "/api/picker/spin/",
            {"date": random_day.isoformat(), "only_unpresented": True},
            format="json",
        )
        self.assertEqual(spin.status_code, 201)
        spin_id = spin.data["spin_id"]

        self.assertEqual(
            self.advisor1_client.post("/api/picker/spin/", {"date": random_day.isoformat()}, format="json").status_code,
            409,
        )
        self.assertEqual(
            self.advisor2_client.post("/api/picker/confirm/", {"date": random_day.isoformat(), "spin_id": spin_id}, format="json").status_code,
            403,
        )
        confirm = self.advisor1_client.post(
            "/api/picker/confirm/",
            {"date": random_day.isoformat(), "spin_id": spin_id},
            format="json",
        )
        self.assertEqual(confirm.status_code, 201)
        self.assertEqual(confirm.data["state"]["current_slot_index"], 1)

        self.assertEqual(
            self.advisor1_client.post("/api/picker/undo/", {"date": random_day.isoformat()}, format="json").status_code,
            400,
        )
        undo = self.advisor1_client.post(
            "/api/picker/undo/",
            {"date": random_day.isoformat(), "reason": "Wrong click"},
            format="json",
        )
        self.assertEqual(undo.status_code, 200)
        self.assertEqual(undo.data["current_slot_index"], 0)

        # Pending spin cancel
        self.assertEqual(
            self.advisor1_client.post("/api/picker/spin/", {"date": random_day.isoformat()}, format="json").status_code,
            201,
        )
        cancel = self.advisor1_client.post(
            "/api/picker/undo/",
            {"date": random_day.isoformat(), "reason": "Cancel spin"},
            format="json",
        )
        self.assertEqual(cancel.status_code, 200)
        self.assertTrue(cancel.data["undone_pending_spin"])

    def test_scrum_teams_endpoints(self):
        self._create_advisors_and_interns()
        iso_year, iso_week, _ = timezone.localdate().isocalendar()
        week_key = f"{iso_year}-W{iso_week:02d}"

        empty_res = self.intern1_client.get(f"/api/scrum/teams/?week={week_key}")
        self.assertEqual(empty_res.status_code, 200)
        self.assertIsNone(empty_res.data)

        self.assertEqual(
            self.intern1_client.post("/api/scrum/teams/generate/", {"weekKey": week_key}, format="json").status_code,
            403,
        )
        self.assertEqual(
            self.advisor1_client.post("/api/scrum/teams/generate/", {"weekKey": "bad-week"}, format="json").status_code,
            400,
        )

        gen = self.advisor1_client.post(
            "/api/scrum/teams/generate/",
            {"weekKey": week_key},
            format="json",
        )
        self.assertEqual(gen.status_code, 201)
        self.assertEqual(gen.data["week_key"], week_key)
        self.assertEqual(gen.data["total_students"], 3)
        self.assertEqual(gen.data["unassigned_count"], 0)
        # Divided strictly by advisor: adv1 (2 interns) and adv2 (1 intern)
        self.assertEqual(len(gen.data["teams"]), 2)
        for team in gen.data["teams"]:
            member_advisors = {m["advisor_id"] for m in team["members"]}
            self.assertEqual(len(member_advisors), 1)
            self.assertEqual(member_advisors, {str(team["advisor_id"])})

        # Cannot generate twice for same week without regenerate=True
        self.assertEqual(
            self.admin_client.post("/api/scrum/teams/generate/", {"week_key": week_key}, format="json").status_code,
            400,
        )

        # Assign a new intern under advisor1 -> detected as unassigned
        new_int = self.admin_client.post(
            "/api/interns/",
            {"name": "New Intern", "email": "newscrum@test.com", "password": "StrongPass123!", "advisor_id": self.adv1_id},
            format="json",
        )
        self.assertEqual(new_int.status_code, 201)
        fetched = self.intern1_client.get(f"/api/scrum/teams/?week={week_key}")
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(fetched.data["unassigned_count"], 1)

        # Option 1: Add new intern to existing advisor-matched team
        added = self.admin_client.post(
            "/api/scrum/teams/assign-new/",
            {"week_key": week_key},
            format="json",
        )
        self.assertEqual(added.status_code, 200)
        self.assertEqual(added.data["total_students"], 4)
        self.assertEqual(added.data["unassigned_count"], 0)
        adv1_teams = [t for t in added.data["teams"] if str(t["advisor_id"]) == self.adv1_id]
        self.assertEqual(len(adv1_teams), 1)
        self.assertEqual(len(adv1_teams[0]["members"]), 3)

        # Option 2: Regenerate all scrum teams for the week
        regen = self.admin_client.post(
            "/api/scrum/teams/generate/",
            {"week_key": week_key, "regenerate": True},
            format="json",
        )
        self.assertEqual(regen.status_code, 201)
        self.assertEqual(regen.data["total_students"], 4)
        self.assertEqual(len(regen.data["teams"]), 2)

        # Edit existing scrum team (change team name & leader)
        target_team = next(t for t in regen.data["teams"] if str(t["advisor_id"]) == self.adv1_id)
        new_leader = next(m for m in target_team["members"] if m["id"] != target_team["leader_id"])
        edited = self.advisor1_client.patch(
            f"/api/scrum/teams/{target_team['id']}/",
            {"name": "Alpha Group", "leader_id": new_leader["id"]},
            format="json",
        )
        self.assertEqual(edited.status_code, 200)
        edited_team = next(t for t in edited.data["teams"] if t["id"] == target_team["id"])
        self.assertEqual(edited_team["name"], "Alpha Group")
        self.assertEqual(edited_team["leader_id"], new_leader["id"])

    def test_presentations_endpoints(self):
        self._create_advisors_and_interns()
        today = timezone.localdate()
        # Find next Wednesday and next Thursday
        days_until_wed = (2 - today.weekday()) % 7 or 7
        wednesday = today + timedelta(days=days_until_wed)
        thursday = wednesday + timedelta(days=1)

        self.assertEqual(
            self.intern1_client.post("/api/presentations/", {"internId": self.int1_id}, format="json").status_code,
            403,
        )
        self.assertEqual(
            self.advisor1_client.post("/api/presentations/", {"internId": self.int3_id}, format="json").status_code,
            403,
        )

        created = self.advisor1_client.post(
            "/api/presentations/",
            {"internId": self.int1_id, "topic": "Django REST", "scheduledDate": thursday.isoformat()},
            format="json",
        )
        self.assertEqual(created.status_code, 201)
        pres_id = created.data["id"]
        self.assertEqual(created.data["stage"], "Internal Presentation")
        self.assertEqual(created.data["status"], "Scheduled")

        # Duplicate add blocked
        self.assertEqual(
            self.advisor1_client.post("/api/presentations/", {"internId": self.int1_id}, format="json").status_code,
            400,
        )

        # Intern sees only own record
        self.assertEqual(len(self.intern1_client.get("/api/presentations/").data), 1)
        self.assertEqual(len(self.intern2_client.get("/api/presentations/").data), 0)

        # Evaluate Needs Improvement -> retake schedule
        eval1 = self.advisor1_client.post(
            f"/api/presentations/{pres_id}/evaluate/",
            {"result": "Needs Improvement", "feedback": "Add tests"},
            format="json",
        )
        self.assertEqual(eval1.status_code, 200)
        self.assertEqual(eval1.data["status"], "Needs Improvement")
        self.assertEqual(len(eval1.data["history"]), 1)

        retake = self.advisor1_client.post(
            f"/api/presentations/{pres_id}/schedule/",
            {"date": (thursday + timedelta(days=1)).isoformat(), "isRetake": True},
            format="json",
        )
        self.assertEqual(retake.status_code, 200)
        self.assertEqual(retake.data["status"], "Retake Scheduled")

        # Advance Internal -> Mock -> TechSpark
        eval2 = self.advisor1_client.post(
            f"/api/presentations/{pres_id}/evaluate/",
            {"result": "Selected for Mock", "feedback": "Good"},
            format="json",
        )
        self.assertEqual(eval2.status_code, 200)
        self.assertEqual(eval2.data["stage"], "Mock Presentation")

        # Non-Wednesday rejected for TechSpark
        self.assertEqual(
            self.advisor1_client.post(
                f"/api/presentations/{pres_id}/evaluate/",
                {"result": "Ready for TechSpark", "nextDate": thursday.isoformat()},
                format="json",
            ).status_code,
            400,
        )

        eval3 = self.advisor1_client.post(
            f"/api/presentations/{pres_id}/evaluate/",
            {"result": "Ready for TechSpark", "nextDate": wednesday.isoformat()},
            format="json",
        )
        self.assertEqual(eval3.status_code, 200)
        self.assertEqual(eval3.data["stage"], "TechSpark")
        self.assertEqual(eval3.data["status"], "Scheduled")

        eval4 = self.advisor1_client.post(
            f"/api/presentations/{pres_id}/evaluate/",
            {"result": "Completed", "feedback": "Great session"},
            format="json",
        )
        self.assertEqual(eval4.status_code, 200)
        self.assertEqual(eval4.data["status"], "Completed")

        # Delete
        self.assertEqual(self.advisor1_client.delete(f"/api/presentations/{pres_id}/").status_code, 204)

    def test_habits_endpoints(self):
        self._create_advisors_and_interns()
        today = timezone.localdate()
        month_key = today.strftime("%Y-%m")
        future_date = today + timedelta(days=1)

        self.assertEqual(self.advisor1_client.get("/api/habits/").status_code, 403)
        self.assertEqual(
            self.intern1_client.post("/api/habits/", {"monthKey": "bad", "name": "Code"}, format="json").status_code,
            400,
        )

        created = self.intern1_client.post(
            "/api/habits/",
            {"monthKey": month_key, "name": "DSA Practice", "description": "2 problems"},
            format="json",
        )
        self.assertEqual(created.status_code, 201)
        habit_id = created.data["id"]

        # Other intern cannot access or toggle
        self.assertEqual(self.intern2_client.get(f"/api/habits/{habit_id}/").status_code, 404)
        self.assertEqual(
            self.intern2_client.post(f"/api/habits/{habit_id}/toggle/", {"dateKey": today.isoformat()}, format="json").status_code,
            404,
        )

        # Toggle today on & off, reject future date
        toggled_on = self.intern1_client.post(
            f"/api/habits/{habit_id}/toggle/",
            {"dateKey": today.isoformat()},
            format="json",
        )
        self.assertEqual(toggled_on.status_code, 200)
        self.assertEqual(toggled_on.data["completed_dates"], [today.isoformat()])

        toggled_off = self.intern1_client.post(
            f"/api/habits/{habit_id}/toggle/",
            {"dateKey": today.isoformat()},
            format="json",
        )
        self.assertEqual(toggled_off.status_code, 200)
        self.assertEqual(toggled_off.data["completed_dates"], [])

        self.assertEqual(
            self.intern1_client.post(
                f"/api/habits/{habit_id}/toggle/",
                {"dateKey": future_date.isoformat()},
                format="json",
            ).status_code,
            400,
        )

        # Update & monthly limit (10)
        patched = self.intern1_client.patch(
            f"/api/habits/{habit_id}/",
            {"name": "DSA Daily"},
            format="json",
        )
        self.assertEqual(patched.status_code, 200)
        self.assertEqual(patched.data["name"], "DSA Daily")

        for idx in range(9):
            res = self.intern1_client.post(
                "/api/habits/",
                {"monthKey": month_key, "name": f"Habit {idx + 2}"},
                format="json",
            )
            self.assertEqual(res.status_code, 201)

        over_limit = self.intern1_client.post(
            "/api/habits/",
            {"monthKey": month_key, "name": "Habit 11"},
            format="json",
        )
        self.assertEqual(over_limit.status_code, 400)

        listed = self.intern1_client.get(f"/api/habits/?month={month_key}")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.data), 10)

        self.assertEqual(self.intern1_client.delete(f"/api/habits/{habit_id}/").status_code, 204)

    def test_requeue_postponed_and_needs_improvement(self):
        self._create_advisors_and_interns()
        today = timezone.localdate()
        day1 = today + timedelta(days=3)
        day2 = today + timedelta(days=4)

        s1 = self.admin_client.post("/api/sessions/", {"date": day1.isoformat(), "day_type": "normal"}, format="json").data
        s2 = self.admin_client.post("/api/sessions/", {"date": day2.isoformat(), "day_type": "normal"}, format="json").data

        # Assign int1 on day1 and mark postponed
        self.advisor1_client.post(f"/api/sessions/{s1['id']}/slots/{s1['slots'][0]['id']}/assign/", {"intern_id": self.int1_id}, format="json")
        self.advisor1_client.post(f"/api/sessions/{s1['id']}/slots/{s1['slots'][0]['id']}/complete/", {"status": "postponed", "note": "Reschedule"}, format="json")

        # Mark int2 as Needs Improvement in Presentations, int3 (adv2) also Needs Improvement
        p2 = self.advisor1_client.post("/api/presentations/", {"internId": self.int2_id}, format="json").data
        self.advisor1_client.post(f"/api/presentations/{p2['id']}/evaluate/", {"result": "Needs Improvement", "feedback": "Practice"}, format="json")
        p3 = self.advisor2_client.post("/api/presentations/", {"internId": self.int3_id}, format="json").data
        self.advisor2_client.post(f"/api/presentations/{p3['id']}/evaluate/", {"result": "Needs Improvement", "feedback": "Practice"}, format="json")

        # Intern blocked
        self.assertEqual(self.intern1_client.get("/api/requeue/").status_code, 403)

        # Advisor1 sees only own group (int1 postponed + int2 needs improvement)
        adv_q = self.advisor1_client.get("/api/requeue/")
        self.assertEqual(adv_q.status_code, 200)
        self.assertEqual(len(adv_q.data["postponed_slots"]), 1)
        self.assertEqual(len(adv_q.data["needs_improvement"]), 1)
        self.assertEqual({c["intern_id"] for c in adv_q.data["candidates"]}, {self.int1_id, self.int2_id})

        # Admin sees all 3
        adm_q = self.admin_client.get("/api/requeue/")
        self.assertEqual(adm_q.status_code, 200)
        self.assertEqual(len(adm_q.data["candidates"]), 3)

        # Advisor1 picks int2 (from Needs Improvement) into day1's postponed slot
        picked_manual = self.advisor1_client.post(
            "/api/requeue/pick/",
            {"session_id": s1["id"], "slot_id": s1["slots"][0]["id"], "intern_id": self.int2_id},
            format="json",
        )
        self.assertEqual(picked_manual.status_code, 200)
        self.assertEqual(picked_manual.data["picked_intern_id"], self.int2_id)
        self.assertEqual(picked_manual.data["slot"]["status"], "Assigned")

        # Advisor1 cannot pick adv2's intern (int3)
        self.assertEqual(
            self.advisor1_client.post(
                "/api/requeue/pick/",
                {"session_id": s2["id"], "slot_id": s2["slots"][0]["id"], "intern_id": self.int3_id},
                format="json",
            ).status_code,
            403,
        )

        # Random pick from remaining queue into day2 open slot
        picked_random = self.advisor1_client.post(
            "/api/requeue/pick/",
            {"session_id": s2["id"], "slot_id": s2["slots"][0]["id"]},
            format="json",
        )
        self.assertEqual(picked_random.status_code, 200)
        self.assertEqual(picked_random.data["picked_intern_id"], self.int2_id)

    def test_sessions_and_interns_pagination(self):
        self._create_advisors_and_interns()
        today = timezone.localdate()
        self.admin_client.post(
            "/api/sessions/generate/",
            {"from": (today + timedelta(days=1)).isoformat(), "to": (today + timedelta(days=5)).isoformat()},
            format="json",
        )

        # Interns pagination
        page1 = self.admin_client.get("/api/interns/?page=1&page_size=2")
        self.assertEqual(page1.status_code, 200)
        self.assertEqual(page1.data["count"], 3)
        self.assertEqual(len(page1.data["results"]), 2)
        self.assertIsNotNone(page1.data["next"])
        self.assertIsNone(page1.data["previous"])

        page2 = self.admin_client.get("/api/interns/?page=2&page_size=2")
        self.assertEqual(page2.status_code, 200)
        self.assertEqual(len(page2.data["results"]), 1)
        self.assertIsNone(page2.data["next"])
        self.assertIsNotNone(page2.data["previous"])

        all_interns = self.admin_client.get("/api/interns/?all=true")
        self.assertEqual(all_interns.status_code, 200)
        self.assertIsInstance(all_interns.data, list)
        self.assertEqual(len(all_interns.data), 3)

        self.assertEqual(self.admin_client.get("/api/interns/?page=99&page_size=2").status_code, 404)

        # Sessions pagination
        all_sessions = self.admin_client.get("/api/sessions/?all=true")
        self.assertEqual(all_sessions.status_code, 200)
        total_sessions = len(all_sessions.data)
        self.assertGreaterEqual(total_sessions, 4)

        s_page1 = self.admin_client.get("/api/sessions/?page=1&page_size=2")
        self.assertEqual(s_page1.status_code, 200)
        self.assertEqual(s_page1.data["count"], total_sessions)
        self.assertEqual(len(s_page1.data["results"]), 2)
        self.assertIsNotNone(s_page1.data["next"])
        self.assertIsNone(s_page1.data["previous"])

        s_page2 = self.admin_client.get("/api/sessions/?page=2&page_size=2")
        self.assertEqual(s_page2.status_code, 200)
        self.assertIsNotNone(s_page2.data["previous"])
        self.assertEqual(self.admin_client.get("/api/sessions/?page=99&page_size=2").status_code, 404)

    def test_daily_attendance_and_requeue_present_fallback(self):
        self._create_advisors_and_interns()
        today = timezone.localdate()
        day1 = today + timedelta(days=3)

        # Create normal session with open slots and no postponed/needs-improvement interns
        s1 = self.admin_client.post("/api/sessions/", {"date": day1.isoformat(), "day_type": "normal"}, format="json").data

        # Intern cannot access /api/attendance/
        self.assertEqual(self.intern1_client.get("/api/attendance/").status_code, 403)

        # Picking before any postponed or present interns fails cleanly
        empty_pick = self.advisor1_client.post(
            "/api/requeue/pick/",
            {"session_id": s1["id"], "slot_id": s1["slots"][0]["id"]},
            format="json",
        )
        self.assertEqual(empty_pick.status_code, 400)

        # Advisor1 sees only own 2 interns in /api/attendance/ even on dates without a session
        adv_att = self.advisor1_client.get(f"/api/attendance/?date={today.isoformat()}")
        self.assertEqual(adv_att.status_code, 200)
        self.assertEqual(adv_att.data["total_count"], 2)

        # Advisor1 cannot mark attendance for Advisor2's intern
        self.assertEqual(
            self.advisor1_client.put(
                "/api/attendance/",
                {"date": today.isoformat(), "present_ids": [self.int1_id, self.int3_id]},
                format="json",
            ).status_code,
            403,
        )

        # Advisor1 marks int1 present for day1
        marked = self.advisor1_client.put(
            "/api/attendance/",
            {"date": day1.isoformat(), "present_ids": [self.int1_id]},
            format="json",
        )
        self.assertEqual(marked.status_code, 200)
        self.assertEqual(marked.data["present_count"], 1)

        # With zero postponed/needs-improvement interns, /api/requeue/ falls back to present interns
        q = self.advisor1_client.get(f"/api/requeue/?date={day1.isoformat()}")
        self.assertEqual(q.status_code, 200)
        self.assertEqual(q.data["pool_mode"], "present")
        self.assertEqual([c["intern_id"] for c in q.data["candidates"]], [self.int1_id])

        # Advisor1 can pick from present interns into open slot
        picked = self.advisor1_client.post(
            "/api/requeue/pick/",
            {"session_id": s1["id"], "slot_id": s1["slots"][0]["id"]},
            format="json",
        )
        self.assertEqual(picked.status_code, 200)
        self.assertEqual(picked.data["picked_intern_id"], self.int1_id)

        # Admin sees all 3 interns in /api/attendance/ and marks int3 present too
        adm_att = self.admin_client.get(f"/api/attendance/?date={day1.isoformat()}")
        self.assertEqual(adm_att.data["total_count"], 3)
        self.assertEqual(adm_att.data["present_count"], 1)
        adm_mark = self.admin_client.put(
            "/api/attendance/",
            {"date": day1.isoformat(), "present_ids": [self.int1_id, self.int3_id]},
            format="json",
        )
        self.assertEqual(adm_mark.status_code, 200)
        self.assertEqual(adm_mark.data["present_count"], 2)

    def test_auto_generate_morning_session_advisor_balance_cycle(self):
        self._create_advisors_and_interns()
        # Advisor1 starts with 2 interns; add 4 more (6 total). Advisor2 starts with 1; add 5 more (6 total).
        for idx in range(4):
            self.assertEqual(
                self.admin_client.post(
                    "/api/interns/",
                    {"name": f"Adv1 Extra{idx}", "email": f"a1ex{idx}@test.com", "password": "StrongPass123!", "advisor_id": self.adv1_id},
                    format="json",
                ).status_code,
                201,
            )
        for idx in range(5):
            self.assertEqual(
                self.admin_client.post(
                    "/api/interns/",
                    {"name": f"Adv2 Extra{idx}", "email": f"a2ex{idx}@test.com", "password": "StrongPass123!", "advisor_id": self.adv2_id},
                    format="json",
                ).status_code,
                201,
            )

        # Find two consecutive working days (Mon-Sat)
        start = timezone.localdate() + timedelta(days=1)
        while start.weekday() == 6 or (start + timedelta(days=1)).weekday() == 6:
            start += timedelta(days=1)
        end = start + timedelta(days=1)

        gen = self.admin_client.post(
            "/api/sessions/generate/",
            {"from": start.isoformat(), "to": end.isoformat(), "day_type": "normal"},
            format="json",
        )
        self.assertEqual(gen.status_code, 201)
        self.assertEqual(gen.data["created_count"], 2)

        d1_slots = gen.data["sessions"][0]["slots"]
        d2_slots = gen.data["sessions"][1]["slots"]

        adv1_name = User.objects.get(pk=self.adv1_id).full_name
        adv2_name = User.objects.get(pk=self.adv2_id).full_name

        # Day 1 (9 slots): Adv1 (6 interns) + Adv2 first 3 interns -> Adv2 has 3 balance interns left
        d1_advisors = [s["advisor_name"] for s in d1_slots]
        self.assertEqual(d1_advisors[:6], [adv1_name] * 6)
        self.assertEqual(d1_advisors[6:], [adv2_name] * 3)

        # Day 2 (9 slots): Adv2's 3 balance interns first, then cycle repeats back to Adv1's 6 interns
        d2_advisors = [s["advisor_name"] for s in d2_slots]
        self.assertEqual(d2_advisors[:3], [adv2_name] * 3)
        self.assertEqual(d2_advisors[3:], [adv1_name] * 6)

        # Verify equal opportunity across all 12 interns (each got 1 or 2 slots, max diff <= 1)
        all_assigned = [s["intern_id"] for s in d1_slots + d2_slots]
        counts = {uid: all_assigned.count(uid) for uid in set(all_assigned)}
        self.assertEqual(len(counts), 12)
        self.assertLessEqual(max(counts.values()) - min(counts.values()), 1)

        # Past day with open slots must be ignored by auto-fill-next; it targets >= today
        yesterday = timezone.localdate() - timedelta(days=1)
        self.admin_client.post("/api/sessions/", {"date": yesterday.isoformat(), "day_type": "normal"}, format="json")
        next_res = self.admin_client.post("/api/sessions/auto-fill-next/", {}, format="json")
        self.assertEqual(next_res.status_code, 200)
        self.assertGreaterEqual(next_res.data["session"]["date"], timezone.localdate().isoformat())
        self.assertGreater(next_res.data["assigned_count"], 0)

        # Advisors can auto-generate morning sessions and reschedule scheduled days; interns remain blocked
        adv_gen_day = end + timedelta(days=4)
        while adv_gen_day.weekday() == 6:
            adv_gen_day += timedelta(days=1)
        self.assertEqual(
            self.intern1_client.post(
                "/api/sessions/generate/",
                {"from": adv_gen_day.isoformat(), "to": adv_gen_day.isoformat(), "day_type": "normal"},
                format="json",
            ).status_code,
            403,
        )
        adv_gen = self.advisor1_client.post(
            "/api/sessions/generate/",
            {"from": adv_gen_day.isoformat(), "to": adv_gen_day.isoformat(), "day_type": "normal"},
            format="json",
        )
        self.assertEqual(adv_gen.status_code, 201)
        self.assertEqual(adv_gen.data["created_count"], 1)
        adv_sess_id = adv_gen.data["sessions"][0]["id"]

        # Reschedule guard: Sunday rejected, past date rejected, valid future workday succeeds
        next_sunday = adv_gen_day + timedelta(days=(6 - adv_gen_day.weekday()) % 7 or 7)
        self.assertEqual(
            self.advisor1_client.post(
                f"/api/sessions/{adv_sess_id}/reschedule/",
                {"date": next_sunday.isoformat()},
                format="json",
            ).status_code,
            400,
        )
        self.assertEqual(
            self.advisor1_client.post(
                f"/api/sessions/{adv_sess_id}/reschedule/",
                {"date": yesterday.isoformat()},
                format="json",
            ).status_code,
            400,
        )
        moved_date = next_sunday + timedelta(days=1)
        rescheduled = self.advisor1_client.post(
            f"/api/sessions/{adv_sess_id}/reschedule/",
            {"date": moved_date.isoformat(), "reason": "Holiday shift"},
            format="json",
        )
        self.assertEqual(rescheduled.status_code, 200)
        self.assertEqual(rescheduled.data["date"], moved_date.isoformat())
        self.assertTrue(all(slot["intern_id"] is None and slot["status"] == "Unassigned" for slot in rescheduled.data["slots"]))

        # Remove scheduled session day (only managers, blocks interns)
        self.assertEqual(self.intern1_client.delete(f"/api/sessions/{adv_sess_id}/").status_code, 403)
        deleted = self.advisor1_client.delete(f"/api/sessions/{adv_sess_id}/")
        self.assertEqual(deleted.status_code, 204)
        self.assertFalse(SessionDay.objects.filter(pk=adv_sess_id).exists())
