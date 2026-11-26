export async function POST(req: Request) {
  try {
    const body = await req.json();
    const { email, password } = body;

    if (!email || !password) {
      return Response.json({ message: "Email and password are required" }, { status: 400 });
    }

    // In local development or standalone testing:
    const username = email.split("@")[0] || "User";
    return Response.json({
      access_token: `aegis-tok-${Buffer.from(email).toString("base64")}`,
      refresh_token: `aegis-ref-${Buffer.from(email).toString("base64")}`,
      token_type: "bearer",
      user: {
        user_id: `usr_${Buffer.from(email).toString("hex").slice(0, 12)}`,
        username: username,
        email: email
      }
    });
  } catch (error) {
    return Response.json({ message: "Internal server error" }, { status: 500 });
  }
}
