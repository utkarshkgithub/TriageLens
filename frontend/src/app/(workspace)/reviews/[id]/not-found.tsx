import Link from "next/link";
export default function ReviewNotFound() {
  return (
    <main className="main-content">
      <div className="page-heading">
        <div>
          <h1>Review not found</h1>
          <p>No review is available at this address for your account.</p>
        </div>
      </div>
      <Link href="/reviews" className="back-link">
        Back to your reviews
      </Link>
    </main>
  );
}
