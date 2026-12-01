CREATE TABLE "web"."auth_rate_limits" (
	"operation" text NOT NULL,
	"subject" text NOT NULL,
	"window_start" timestamp with time zone NOT NULL,
	"count" integer NOT NULL,
	CONSTRAINT "auth_rate_limits_operation_subject_window_start_pk" PRIMARY KEY("operation","subject","window_start")
);
--> statement-breakpoint
CREATE INDEX "auth_rate_limits_window_idx" ON "web"."auth_rate_limits" USING btree ("window_start");