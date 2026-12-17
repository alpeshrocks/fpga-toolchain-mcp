`timescale 1ns / 1ps
module hidden_tb;
    reg  [7:0] a, b;
    wire [7:0] sum;
    wire       saturated;
    integer    errors = 0;
    integer    i, k;
    integer    exact;

    saturating_add dut (.a(a), .b(b), .sum(sum), .saturated(saturated));

    initial begin
        for (i = 0; i < 256; i = i + 17) begin
            for (k = 0; k < 256; k = k + 15) begin
                a = i[7:0];
                b = k[7:0];
                #1;
                exact = i + k;
                if (exact > 255) begin
                    if (sum !== 8'hFF || saturated !== 1'b1) begin
                        $display("FAIL: %0d + %0d gave sum=%0d saturated=%b, expected 255 and 1 at t=%0t",
                                 i, k, sum, saturated, $time);
                        errors = errors + 1;
                    end
                end else if (sum !== exact[7:0] || saturated !== 1'b0) begin
                    $display("FAIL: %0d + %0d gave sum=%0d saturated=%b at t=%0t", i, k, sum, saturated, $time);
                    errors = errors + 1;
                end
            end
        end
        if (errors == 0) $display("PASS: saturating_add");
        $finish;
    end
endmodule
