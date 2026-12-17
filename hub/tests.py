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
        self.assertEqual(len(self.admin_client.get("/api/interns/").data), 3)
        self.assertEqual(len(self.advisor1_client.get("/api/interns/").data), 2)
        self.assertEqual(len(self.intern1_client.get("/api/interns/").data), 1)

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
        self.assertEqual(
            self.admin_client.post("/api/sessions/generate/", {"from": gen_start.isoformat(), "to": gen_end.isoformat()}, format="json").status_code,
            201,
        )
        self.assertEqual(
            len(self.admin_client.get(f"/api/sessions/?from={day1.isoformat()}&to={day1.isoformat()}&day_type=normal").data),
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
        self.assertIsNone(priv.data["slots"][1]["intern_id"])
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
        self.assertEqual(len(gen.data["teams"]), 1)
        self.assertEqual(len(gen.data["teams"][0]["members"]), 3)

        # Cannot generate twice for same week
        self.assertEqual(
            self.admin_client.post("/api/scrum/teams/generate/", {"week_key": week_key}, format="json").status_code,
            400,
        )

        fetched = self.intern1_client.get(f"/api/scrum/teams/?week={week_key}")
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(fetched.data["week_key"], week_key)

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
