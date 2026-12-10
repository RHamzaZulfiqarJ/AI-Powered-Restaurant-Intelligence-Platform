-- The SQLite schema of the server before SQL Server (3.11 to 3.15): schema only, no data.
-- Used to test the one-time import (import-sqlite).

CREATE TABLE "Alerts" (
    "Id" INTEGER NOT NULL CONSTRAINT "PK_Alerts" PRIMARY KEY AUTOINCREMENT,
    "ConditionKey" TEXT NOT NULL,
    "Type" TEXT NOT NULL,
    "Severity" TEXT NOT NULL,
    "PipelineId" TEXT NOT NULL,
    "CameraId" TEXT NULL,
    "TableId" TEXT NULL,
    "Message" TEXT NOT NULL,
    "RaisedAt" INTEGER NOT NULL,
    "ClearedAt" INTEGER NULL,
    "AcknowledgedAt" INTEGER NULL,
    "AcknowledgedBy" TEXT NULL
);

CREATE TABLE "AspNetRoleClaims" (
    "Id" INTEGER NOT NULL CONSTRAINT "PK_AspNetRoleClaims" PRIMARY KEY AUTOINCREMENT,
    "RoleId" TEXT NOT NULL,
    "ClaimType" TEXT NULL,
    "ClaimValue" TEXT NULL,
    CONSTRAINT "FK_AspNetRoleClaims_AspNetRoles_RoleId" FOREIGN KEY ("RoleId") REFERENCES "AspNetRoles" ("Id") ON DELETE CASCADE
);

CREATE TABLE "AspNetRoles" (
    "Id" TEXT NOT NULL CONSTRAINT "PK_AspNetRoles" PRIMARY KEY,
    "Name" TEXT NULL,
    "NormalizedName" TEXT NULL,
    "ConcurrencyStamp" TEXT NULL
);

CREATE TABLE "AspNetUserClaims" (
    "Id" INTEGER NOT NULL CONSTRAINT "PK_AspNetUserClaims" PRIMARY KEY AUTOINCREMENT,
    "UserId" TEXT NOT NULL,
    "ClaimType" TEXT NULL,
    "ClaimValue" TEXT NULL,
    CONSTRAINT "FK_AspNetUserClaims_AspNetUsers_UserId" FOREIGN KEY ("UserId") REFERENCES "AspNetUsers" ("Id") ON DELETE CASCADE
);

CREATE TABLE "AspNetUserLogins" (
    "LoginProvider" TEXT NOT NULL,
    "ProviderKey" TEXT NOT NULL,
    "ProviderDisplayName" TEXT NULL,
    "UserId" TEXT NOT NULL,
    CONSTRAINT "PK_AspNetUserLogins" PRIMARY KEY ("LoginProvider", "ProviderKey"),
    CONSTRAINT "FK_AspNetUserLogins_AspNetUsers_UserId" FOREIGN KEY ("UserId") REFERENCES "AspNetUsers" ("Id") ON DELETE CASCADE
);

CREATE TABLE "AspNetUserRoles" (
    "UserId" TEXT NOT NULL,
    "RoleId" TEXT NOT NULL,
    CONSTRAINT "PK_AspNetUserRoles" PRIMARY KEY ("UserId", "RoleId"),
    CONSTRAINT "FK_AspNetUserRoles_AspNetRoles_RoleId" FOREIGN KEY ("RoleId") REFERENCES "AspNetRoles" ("Id") ON DELETE CASCADE,
    CONSTRAINT "FK_AspNetUserRoles_AspNetUsers_UserId" FOREIGN KEY ("UserId") REFERENCES "AspNetUsers" ("Id") ON DELETE CASCADE
);

CREATE TABLE "AspNetUserTokens" (
    "UserId" TEXT NOT NULL,
    "LoginProvider" TEXT NOT NULL,
    "Name" TEXT NOT NULL,
    "Value" TEXT NULL,
    CONSTRAINT "PK_AspNetUserTokens" PRIMARY KEY ("UserId", "LoginProvider", "Name"),
    CONSTRAINT "FK_AspNetUserTokens_AspNetUsers_UserId" FOREIGN KEY ("UserId") REFERENCES "AspNetUsers" ("Id") ON DELETE CASCADE
);

CREATE TABLE "AspNetUsers" (
    "Id" TEXT NOT NULL CONSTRAINT "PK_AspNetUsers" PRIMARY KEY,
    "Branches" TEXT NOT NULL,
    "UserName" TEXT NULL,
    "NormalizedUserName" TEXT NULL,
    "Email" TEXT NULL,
    "NormalizedEmail" TEXT NULL,
    "EmailConfirmed" INTEGER NOT NULL,
    "PasswordHash" TEXT NULL,
    "SecurityStamp" TEXT NULL,
    "ConcurrencyStamp" TEXT NULL,
    "PhoneNumber" TEXT NULL,
    "PhoneNumberConfirmed" INTEGER NOT NULL,
    "TwoFactorEnabled" INTEGER NOT NULL,
    "LockoutEnd" INTEGER NULL,
    "LockoutEnabled" INTEGER NOT NULL,
    "AccessFailedCount" INTEGER NOT NULL
);

CREATE TABLE "CameraHealth" (
    "Id" INTEGER NOT NULL CONSTRAINT "PK_CameraHealth" PRIMARY KEY AUTOINCREMENT,
    "At" INTEGER NOT NULL,
    "Status" TEXT NOT NULL,
    "Fps" REAL NULL,
    "LatencyMs" REAL NULL,
    "PipelineId" TEXT NOT NULL,
    "MessageId" TEXT NOT NULL,
    "CameraId" TEXT NOT NULL,
    "ReceivedAt" INTEGER NOT NULL
);

CREATE TABLE "Cameras" (
    "Id" INTEGER NOT NULL CONSTRAINT "PK_Cameras" PRIMARY KEY AUTOINCREMENT,
    "BranchId" TEXT NOT NULL,
    "Name" TEXT NOT NULL,
    "Timezone" TEXT NOT NULL,
    "SourceType" TEXT NOT NULL,
    "ProcessingFps" REAL NOT NULL,
    "PipelineId" TEXT NOT NULL,
    "MessageId" TEXT NOT NULL,
    "CameraId" TEXT NOT NULL,
    "ReceivedAt" INTEGER NOT NULL,
    "UpsertKey" TEXT NOT NULL,
    "Revision" INTEGER NOT NULL
);

CREATE TABLE "CommandLog" (
    "Id" INTEGER NOT NULL CONSTRAINT "PK_CommandLog" PRIMARY KEY AUTOINCREMENT,
    "PipelineId" TEXT NOT NULL,
    "CameraId" TEXT NOT NULL,
    "Name" TEXT NOT NULL,
    "UserName" TEXT NULL,
    "At" INTEGER NOT NULL,
    "Status" TEXT NOT NULL,
    "Code" TEXT NULL,
    "Message" TEXT NULL,
    "LayoutHash" TEXT NULL
);

CREATE TABLE "HourlyMetrics" (
    "Id" INTEGER NOT NULL CONSTRAINT "PK_HourlyMetrics" PRIMARY KEY AUTOINCREMENT,
    "TableId" TEXT NOT NULL,
    "Hour" INTEGER NOT NULL,
    "InUseSeconds" REAL NOT NULL,
    "UnobservedSeconds" REAL NOT NULL,
    "SessionsStarted" INTEGER NOT NULL,
    "GuestSeconds" REAL NOT NULL,
    "SeatUtilisation" REAL NULL,
    "PipelineId" TEXT NOT NULL,
    "MessageId" TEXT NOT NULL,
    "CameraId" TEXT NOT NULL,
    "ReceivedAt" INTEGER NOT NULL,
    "UpsertKey" TEXT NOT NULL,
    "Revision" INTEGER NOT NULL
);

CREATE TABLE "LayoutVersions" (
    "Id" INTEGER NOT NULL CONSTRAINT "PK_LayoutVersions" PRIMARY KEY AUTOINCREMENT,
    "LayoutHash" TEXT NOT NULL,
    "CreatedAt" INTEGER NOT NULL,
    "Source" TEXT NOT NULL,
    "LayoutJson" TEXT NOT NULL,
    "PipelineId" TEXT NOT NULL,
    "MessageId" TEXT NOT NULL,
    "CameraId" TEXT NOT NULL,
    "ReceivedAt" INTEGER NOT NULL
);

CREATE TABLE "PartySizeChanges" (
    "Id" INTEGER NOT NULL CONSTRAINT "PK_PartySizeChanges" PRIMARY KEY AUTOINCREMENT,
    "TableId" TEXT NOT NULL,
    "At" INTEGER NOT NULL,
    "FromCount" INTEGER NULL,
    "ToCount" INTEGER NULL,
    "Reason" TEXT NOT NULL,
    "SessionNo" INTEGER NULL,
    "RunId" TEXT NULL,
    "LayoutHash" TEXT NULL,
    "PipelineId" TEXT NOT NULL,
    "MessageId" TEXT NOT NULL,
    "CameraId" TEXT NOT NULL,
    "ReceivedAt" INTEGER NOT NULL
);

CREATE TABLE "Runs" (
    "Id" INTEGER NOT NULL CONSTRAINT "PK_Runs" PRIMARY KEY AUTOINCREMENT,
    "RunId" TEXT NOT NULL,
    "StartedAt" INTEGER NOT NULL,
    "EndedAt" INTEGER NULL,
    "LastSeenAt" INTEGER NOT NULL,
    "ResumedFrom" INTEGER NULL,
    "LayoutHash" TEXT NULL,
    "PipelineId" TEXT NOT NULL,
    "MessageId" TEXT NOT NULL,
    "CameraId" TEXT NOT NULL,
    "ReceivedAt" INTEGER NOT NULL,
    "UpsertKey" TEXT NOT NULL,
    "Revision" INTEGER NOT NULL
);

CREATE TABLE "Sessions" (
    "Id" INTEGER NOT NULL CONSTRAINT "PK_Sessions" PRIMARY KEY AUTOINCREMENT,
    "TableId" TEXT NOT NULL,
    "SessionNo" INTEGER NOT NULL,
    "StartedAt" INTEGER NOT NULL,
    "EndedAt" INTEGER NULL,
    "ClearedAt" INTEGER NULL,
    "Status" TEXT NOT NULL,
    "DurationSeconds" REAL NULL,
    "AwaySeconds" REAL NOT NULL,
    "UnobservedSeconds" REAL NOT NULL,
    "PeakCount" INTEGER NOT NULL,
    "AvgCount" REAL NULL,
    "NeededCleaning" INTEGER NOT NULL,
    "CleaningDelaySeconds" REAL NULL,
    "Short" INTEGER NOT NULL,
    "PipelineId" TEXT NOT NULL,
    "MessageId" TEXT NOT NULL,
    "CameraId" TEXT NOT NULL,
    "ReceivedAt" INTEGER NOT NULL,
    "UpsertKey" TEXT NOT NULL,
    "Revision" INTEGER NOT NULL
);

CREATE TABLE "Settings" (
    "Key" TEXT NOT NULL CONSTRAINT "PK_Settings" PRIMARY KEY,
    "ValueJson" TEXT NOT NULL,
    "UpdatedAt" INTEGER NOT NULL,
    "UpdatedBy" TEXT NULL
);

CREATE TABLE "StateChanges" (
    "Id" INTEGER NOT NULL CONSTRAINT "PK_StateChanges" PRIMARY KEY AUTOINCREMENT,
    "TableId" TEXT NOT NULL,
    "At" INTEGER NOT NULL,
    "Since" INTEGER NULL,
    "FromState" TEXT NOT NULL,
    "ToState" TEXT NOT NULL,
    "Reason" TEXT NOT NULL,
    "SessionNo" INTEGER NULL,
    "Base" INTEGER NOT NULL,
    "Shown" INTEGER NOT NULL,
    "RunId" TEXT NULL,
    "LayoutHash" TEXT NULL,
    "PipelineId" TEXT NOT NULL,
    "MessageId" TEXT NOT NULL,
    "CameraId" TEXT NOT NULL,
    "ReceivedAt" INTEGER NOT NULL
);

CREATE INDEX "EmailIndex" ON "AspNetUsers" ("NormalizedEmail");

CREATE INDEX "IX_Alerts_ConditionKey_ClearedAt" ON "Alerts" ("ConditionKey", "ClearedAt");

CREATE INDEX "IX_Alerts_RaisedAt" ON "Alerts" ("RaisedAt");

CREATE INDEX "IX_AspNetRoleClaims_RoleId" ON "AspNetRoleClaims" ("RoleId");

CREATE INDEX "IX_AspNetUserClaims_UserId" ON "AspNetUserClaims" ("UserId");

CREATE INDEX "IX_AspNetUserLogins_UserId" ON "AspNetUserLogins" ("UserId");

CREATE INDEX "IX_AspNetUserRoles_RoleId" ON "AspNetUserRoles" ("RoleId");

CREATE UNIQUE INDEX "IX_CameraHealth_PipelineId_MessageId" ON "CameraHealth" ("PipelineId", "MessageId");

CREATE UNIQUE INDEX "IX_Cameras_PipelineId_UpsertKey" ON "Cameras" ("PipelineId", "UpsertKey");

CREATE INDEX "IX_CommandLog_PipelineId_CameraId_At" ON "CommandLog" ("PipelineId", "CameraId", "At");

CREATE INDEX "IX_HourlyMetrics_Hour" ON "HourlyMetrics" ("Hour");

CREATE UNIQUE INDEX "IX_HourlyMetrics_PipelineId_UpsertKey" ON "HourlyMetrics" ("PipelineId", "UpsertKey");

CREATE INDEX "IX_LayoutVersions_PipelineId_CameraId_CreatedAt" ON "LayoutVersions" ("PipelineId", "CameraId", "CreatedAt");

CREATE UNIQUE INDEX "IX_LayoutVersions_PipelineId_MessageId" ON "LayoutVersions" ("PipelineId", "MessageId");

CREATE INDEX "IX_PartySizeChanges_PipelineId_CameraId_TableId" ON "PartySizeChanges" ("PipelineId", "CameraId", "TableId");

CREATE UNIQUE INDEX "IX_PartySizeChanges_PipelineId_MessageId" ON "PartySizeChanges" ("PipelineId", "MessageId");

CREATE UNIQUE INDEX "IX_Runs_PipelineId_UpsertKey" ON "Runs" ("PipelineId", "UpsertKey");

CREATE INDEX "IX_Sessions_PipelineId_CameraId_TableId" ON "Sessions" ("PipelineId", "CameraId", "TableId");

CREATE UNIQUE INDEX "IX_Sessions_PipelineId_UpsertKey" ON "Sessions" ("PipelineId", "UpsertKey");

CREATE INDEX "IX_Sessions_StartedAt" ON "Sessions" ("StartedAt");

CREATE INDEX "IX_StateChanges_At" ON "StateChanges" ("At");

CREATE INDEX "IX_StateChanges_PipelineId_CameraId_TableId" ON "StateChanges" ("PipelineId", "CameraId", "TableId");

CREATE UNIQUE INDEX "IX_StateChanges_PipelineId_MessageId" ON "StateChanges" ("PipelineId", "MessageId");

CREATE UNIQUE INDEX "RoleNameIndex" ON "AspNetRoles" ("NormalizedName");

CREATE UNIQUE INDEX "UserNameIndex" ON "AspNetUsers" ("NormalizedUserName");
